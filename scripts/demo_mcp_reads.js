/* Read-only JSONL relay for one already started Demo worker or read rehearsal.
 *
 * Use a reviewed clean checkout and verify this file against that same commit
 * before loading it. Bind executeRead to ONE genuine eToro execute_read, readUsage
 * to get_usage_limits, and write to write_stdin. Use the worker's private_stdin
 * (or stty -echo -icanon min 1 time 0 before exec on a PTY). Never use an
 * echoing terminal. Do not print cells, callbacks, arguments or tool results.
 *
 *   const privateEvents = new WeakMap();
 *   const relay = createDemoReadRelay({executeRead, readUsage, write,
 *                                     echoDisabled: true}, privateEvents);
 *   let report = await relay(firstCell);
 *
 * 'paused' is a hard stop. The trusted calling host may take the private
 * event once from privateEvents.get(report), then privateEvents.delete(report).
 * For place the private value is a one-use function. Invoke it only at the
 * immediate handoff; a null value means stop for lookup, never resend. Handle
 * prepare separately. At approval show the exact confirmation, warnings, costs,
 * limits, expiry and hash and wait for the user's explicit exact approval. Only
 * the trusted host supplies a boundary reply to the original worker. Pass the
 * resulting cell back to the same relay after prepare or approval. If the host
 * must yield at approval, retain only report.cursor (no token), then use it
 * as the third argument with the same connection and original worker after
 * explicit approval. A cursor can resume reads only. Placement is
 * outside this relay, even after approval. Never persist or log a token, move
 * it between isolates, or retry an uncertain delivery. After a possible send,
 * use lookup only. Missing private state or 'held' requires inspection.
 */
function createDemoReadRelay(api, privateEvents, cursor = null) {
  let sessionId = null, sequence = 0, readCalls = 0, usageCalls = 0;
  let busy = false, closed = false, pending = null, phase = "prepare";
  const now = api?.clock ?? Date.now;
  if (cursor !== null) {
    if (!Number.isSafeInteger(cursor?.sessionId) || cursor.sessionId <= 0 ||
        !Number.isSafeInteger(cursor.sequence) || cursor.sequence < 1 || cursor.sequence > 24)
      throw Error("invalid_read_cursor");
    sessionId = cursor.sessionId;
    sequence = cursor.sequence;
    phase = "place";
    usageCalls = 1;
  }
  const {object, exact, parse, checkedLine} = demoReadCodec();
  const routes = [];
  const probeRoutes = ["/api/v2/market-data/instruments", "/api/v1/me",
    "/api/v1/trading/info/demo/portfolio", "/api/v1/trading/info/demo/pnl",
    "/api/v1/trading/info/demo/portfolio", "/api/v1/market-data/search",
    "/api/v1/market-data/instruments/rates", "/api/v1/me"];
  const report = (status, fields) => ({status, sessionId, readCalls, usageCalls, ...fields});
  function held(reason) {
    closed = true;
    return report("held", {reason});
  }

  function allowed(a) {
    const q = a.query;
    switch (a.path) {
      case "/api/v1/me":
      case "/api/v1/trading/info/demo/portfolio":
      case "/api/v1/trading/info/demo/pnl":
        return exact(a, "path");
      case "/api/v2/market-data/instruments":
        return exact(a, "path", "query") && exact(q, "instrumentsIds") &&
          q.instrumentsIds === "1004,8757,1142,1749,2072,2110,3006,3252,4238,100001,2039";
      case "/api/v1/market-data/search":
        return exact(a, "path", "query") && exact(q, "fields", "instrumentId", "pageNumber", "pageSize") &&
          q.instrumentId === "1142" && q.pageNumber === "1" && q.pageSize === "100" &&
          q.fields === "internalSymbolFull,isCurrentlyTradable,isExchangeOpen,isActiveInPlatform,isBuyEnabled,isDelisted";
      case "/api/v1/market-data/instruments/rates":
      case "/api/v2/market-data/rates":
        return exact(a, "path", "query") && exact(q, "instrumentIds") && q.instrumentIds === "1142";
      case "/api/v2/trading/info/demo/eligibility": {
        if (!exact(a, "path", "body")) return false;
        const b = parse(a.body);
        return exact(b, "currency", "instrumentIds") && b.currency === "USD" &&
          Array.isArray(b.instrumentIds) && b.instrumentIds.length === 1 && b.instrumentIds[0] === 1142;
      }
      default: return false;
    }
  }

  function pause(boundary, event, next) {
    if (phase !== boundary) return held("unexpected_boundary");
    phase = next;
    pending = report("paused", {boundary});
    if (boundary === "approval") pending.cursor = {sessionId, sequence};
    if (boundary === "place") {
      const deadline = Date.parse(event.dispatch_before);
      const received = now();
      if (!Number.isSafeInteger(received) || !Number.isSafeInteger(deadline) ||
          !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?\+00:00$/.test(event.dispatch_before) ||
          deadline <= received || deadline - received > 5000) return held("expired_handoff_lookup_only");
      privateEvents.set(pending, () => {
        const current = now(), once = event;
        event = null;
        return Number.isSafeInteger(current) && received <= current && current < deadline ? once : null;
      });
    } else privateEvents.set(pending, event);
    if (!next) closed = true;
    return pending;
  }

  function validSummary(e) {
    const times = ["account_ms", "market_ms", "quote_age_ms", "quote_handoff_ms"];
    // A closed market can stop the probe before its rate read. A fresh
    // summary requires the entire account bracket, session and selected rate.
    const fresh = e.market_status === "fresh";
    return !usageCalls && (routes.length === 8 || (!fresh && [6, 7].includes(routes.length))) &&
      routes.every((route, i) => route === probeRoutes[i]) &&
      exact(e, "event", "activation", "catalog_ok", "market_status", ...times) &&
      (!fresh || (e.quote_age_ms < 30000 && e.quote_handoff_ms < 5000)) &&
      e.activation === false && typeof e.catalog_ok === "boolean" &&
      ["fresh", "held", "market_not_open_and_tradable"].includes(e.market_status) &&
      times.every(k => (Number.isSafeInteger(e[k]) && e[k] >= 0) ||
        (e.market_status !== "fresh" && e[k] === null));
  }

  return async function relay(cell) {
    if (closed || busy || !(privateEvents instanceof WeakMap) || api?.echoDisabled !== true ||
        (pending && privateEvents.has(pending))) return held("relay_not_available");
    pending = null;
    busy = true;
    let summary = null, polls = 0;
    try {
      for (;;) {
        if (!object(cell) || typeof cell.output !== "string" || closed) return held("invalid_cell");
        const running = Number.isSafeInteger(cell.session_id) && cell.session_id > 0;
        if (running && cell.exit_code == null) {
          sessionId ??= cell.session_id;
          if (sessionId !== cell.session_id) return held("worker_changed");
        } else if (cell.session_id != null || !Number.isInteger(cell.exit_code)) return held("invalid_worker");
        let chars = "";
        if (cell.output) {
          // Host.call blocks at each request. Two lines, an echo or a partial
          // line cannot safely be attributed to a single tool invocation.
          if (summary || !/^[^\r\n]+\r?\n$/.test(cell.output)) return held("unexpected_output");
          const e = parse(cell.output);
          if (e.event === "demo_reads_complete") {
            if (phase !== "prepare" || !readCalls || !validSummary(e)) return held("invalid_summary");
            summary = e;
          } else if (!running || e.event === "stopped") return held("worker_stopped");
          else if (e.event === "awaiting_approval") {
            if (e.status !== "AWAITING EXACT-ORDER APPROVAL" || !object(e.confirmation) ||
                !/^[0-9a-f]{64}$/.test(e.confirmation_hash) || !e.expires_at) return held("invalid_approval");
            return pause("approval", e, "place");
          } else {
            const keys = ["event", "sequence", "tool", "arguments"];
            if (e.tool === "etoro_place_trade") keys.push("dispatch_before");
            if (!exact(e, ...keys) || e.event !== "tool_request" ||
                e.sequence !== sequence + 1 || ++sequence > 32 || !object(e.arguments)) return held("invalid_request");
            const a = e.arguments;
            if (e.tool === "etoro_prepare_trade" && exact(a, "account", "instrumentId", "direction",
                "amount", "leverage", "orderType") && a.account === "demo" && a.instrumentId === 1142 &&
                a.amount === 10 && a.leverage === 1 && a.direction === "buy" && a.orderType === "mkt")
              return pause("prepare", e, "approval");
            if (e.tool === "etoro_place_trade" && exact(a, "token") && typeof a.token === "string" && a.token)
              return pause("place", e, null);
            const usage = e.tool === "usage";
            if (usage ? !exact(a) || ++usageCalls > 2 : e.tool !== "etoro_execute_read" || !allowed(a))
              return held("unsupported_read");
            if (!usage) { readCalls++; routes.push(a.path); }
            try {
              chars = checkedLine(await (usage ? api.readUsage(a) : api.executeRead(a)), usage);
            } catch { return held("read_unavailable_or_incomplete"); }
          }
        }
        if (!running) {
          closed = true;
          if (!summary) return held("missing_summary");
          return report(cell.exit_code === 0 && summary.catalog_ok && summary.market_status === "fresh"
            ? "complete" : "held", {summary});
        }
        if (closed || (!chars && ++polls > 4)) return held("observation_limit");
        try {
          cell = await api.write({session_id: sessionId, chars, yield_time_ms: 100, max_output_tokens: 10000});
        } catch { return held("delivery_unknown_no_retry"); }
      }
    } catch { return held("invalid_input"); }
    finally { busy = false; }
  };
}
// Independent response identities for each read session. Both relays preserve
// the exact nested text, including numbers outside binary64 precision.
function demoReadCodec() {
  const requestIds = new Set();
  const object = x => !!x && typeof x === "object" && !Array.isArray(x);
  const exact = (x, ...keys) => object(x) && Object.keys(x).length === keys.length &&
    keys.every(k => Object.hasOwn(x, k));
  // JSON.parse alone silently accepts duplicate keys. After syntax validation
  // inspect unescaped names at each object depth, including nested body JSON.
  function parse(text) {
    if (typeof text !== "string" || text.length > 1024 * 1024) throw Error();
    const value = JSON.parse(text), stack = [];
    if (!object(value)) throw Error();
    for (const [token, string, colon] of text.matchAll(/("(?:\\.|[^"\\])*")\s*(:?)|[{}]/g)) {
      if (token === "{") stack.push(new Set());
      else if (token === "}") stack.pop();
      else if (colon) {
        const key = JSON.parse(string), names = stack[stack.length - 1];
        if (names.has(key)) throw Error();
        names.add(key);
      }
    }
    return value;
  }

  function checkedLine(reply, usage, inspectBody = null) {
    // Validate the actual line to be delivered. Never re-encode the nested
    // text/body (which may contain broker decimals beyond JS precision).
    const line = JSON.stringify(reply), raw = parse(line);
    if ((raw.isError != null && raw.isError !== false) || raw.error ||
        (raw.resultType && raw.resultType !== "complete") ||
        !Array.isArray(raw.content) || raw.content.length !== 1 || raw.content[0].type !== "text") throw Error();
    const data = parse(raw.content[0].text);
    if (data.error || data.isError) throw Error();
    if (usage) {
      if (!object(data.rateLimitsByLimitId) && !object(data.rateLimits)) throw Error();
    } else {
      if (data.statusCode !== 200 || data.isSuccess !== true || data.bodyTruncated !== false ||
          data.retryAfterSeconds > 0 || data.rateLimitRemaining === 0 ||
          typeof data.xRequestId !== "string" || !data.xRequestId || requestIds.has(data.xRequestId)) throw Error();
      requestIds.add(data.xRequestId);
      const body = parse(data.body);
      if (inspectBody) inspectBody(body);
    }
    return line + "\n";
  }

  return {object, exact, parse, checkedLine};
}

/* Continue the SAME worker only after the trusted host has delivered its
 * placement response once. Supply the private approval command UUID, the
 * consumed place sequence and the broker's exact lookup query. Prefer orderId
 * as a decimal string, otherwise use a verified referenceId. Never derive
 * either from the command UUID. Missing handles or ambiguous delivery require
 * separate lookup-only recovery. Do not print or persist the context.
 *
 *   const finish = createDemoReconciliationRelay({executeRead, write, echoDisabled:true},
 *     {sessionId, sequence, commandId, lookup})
 *   const report = await finish(firstCellAfterReply)
 *
 * No account values or broker identifiers are returned. The worker owns the
 * economic checks. An acknowledgement or lookup alone cannot report success.
 */
function createDemoReconciliationRelay(api, context) {
  const {object, exact, parse, checkedLine} = demoReadCodec();
  const uuid = x => typeof x === "string" &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(x) && /[1-9a-f]/.test(x);
  const order = x => typeof x === "string" && /^[1-9][0-9]{0,19}$/.test(x);
  const decimal = x => typeof x === "string" && /^-?\d+(?:\.\d+)?$/.test(x);
  const {sessionId, sequence, commandId, lookup} = context ?? {};
  const key = exact(lookup, "orderId") && order(lookup.orderId) ? "orderId" :
    exact(lookup, "referenceId") && uuid(lookup.referenceId) &&
    lookup.referenceId !== commandId ? "referenceId" : null;
  if (!exact(context, "sessionId", "sequence", "commandId", "lookup") ||
      !Number.isSafeInteger(sessionId) || sessionId <= 0 || !Number.isSafeInteger(sequence) ||
      sequence < 1 || sequence > 32 || !uuid(commandId) || !key)
    throw Error("invalid_reconciliation_context");
  const handle = lookup[key];
  const lookupPath = "/api/v2/trading/info/demo/orders:lookup";
  const paths = ["/api/v1/me", "/api/v1/trading/info/demo/portfolio",
    "/api/v1/trading/info/demo/pnl", "/api/v1/trading/info/demo/portfolio", "/api/v1/me", lookupPath];
  let used = false;

  return async function finish(cell) {
    let readCalls = 0, polls = 0, acknowledged = false, full = false, reconciled = false;
    const held = reason => ({status:"held", sessionId, readCalls, reason});
    if (used || api?.echoDisabled !== true) return held("relay_not_available");
    used = true;
    function checkLookup(body) {
      // A partial, pending or empty result still goes to the worker for capture.
      const id = Number.isSafeInteger(body.orderId) ? String(body.orderId) : body.orderId;
      if (!order(id) || (key === "orderId" ? id !== handle :
          body.referenceId != null && body.referenceId !== handle)) throw Error();
      full = (body.status?.id === 3 || body.status?.id === "3") &&
        Array.isArray(body.positionExecutions) && body.positionExecutions.length > 0;
    }
    try {
      for (;;) {
        if (!object(cell) || typeof cell.output !== "string" || cell.output.length > 1024 * 1024)
          return held("invalid_cell");
        const running = cell.session_id === sessionId && cell.exit_code == null;
        if (!running && (cell.session_id != null || !Number.isInteger(cell.exit_code)))
          return held("worker_changed");
        let chars = "";
        if (cell.output) {
          // submitted_once is informational and can precede the first request
          // in one PTY read. No other pair of lines is a valid handoff.
          if (reconciled || !/^(?:[^\r\n]+\r?\n){1,2}$/.test(cell.output)) return held("unexpected_output");
          const events = cell.output.trimEnd().split(/\r?\n/).map(parse);
          if (events[0].event === "submitted_once") {
            const ack = events.shift();
            if (!running || acknowledged || readCalls || !exact(ack, "event", "command_id", "state") ||
                ack.command_id !== commandId || ack.state !== "acknowledged") return held("invalid_acknowledgement");
            acknowledged = true;
          }
          if (events.length > 1) return held("unexpected_output");
          const e = events[0];
          if (e?.event === "reconciled") {
            if (!full || readCalls !== paths.length ||
                !exact(e, "event", "command_id", "pilot_pnl", "committed_capital", "position_count") ||
                e.command_id !== commandId || !decimal(e.pilot_pnl) || !decimal(e.committed_capital) ||
                !Number.isSafeInteger(e.position_count) || e.position_count < 1) return held("invalid_summary");
            reconciled = true;
          } else if (e) {
            const a = e.arguments, path = paths[readCalls], last = path === lookupPath;
            if (!running || !path || !exact(e, "event", "sequence", "tool", "arguments") ||
                e.event !== "tool_request" || e.tool !== "etoro_execute_read" ||
                e.sequence !== sequence + readCalls + 1 || a?.path !== path ||
                !(last ? exact(a, "path", "query") && exact(a.query, key) && a.query[key] === handle :
                  exact(a, "path"))) return held("unexpected_reconciliation_request");
            readCalls++;
            try {
              chars = checkedLine(await api.executeRead(a), false, last ? checkLookup : null);
            } catch { return held("read_unavailable_or_incomplete"); }
          }
        }
        if (!running) return reconciled && cell.exit_code === 0
          ? {status:"complete", sessionId, readCalls, reconciled:true} : held("reconciliation_unconfirmed");
        if (!chars && ++polls > 4) return held("observation_limit");
        try {
          cell = await api.write({session_id:sessionId, chars, yield_time_ms:100, max_output_tokens:10000});
        } catch { return held("delivery_unknown_no_retry"); }
      }
    } catch { return held("invalid_input"); }
  };
}
if (typeof module !== "undefined") module.exports = {createDemoReadRelay, createDemoReconciliationRelay};
