/* Read-only timing diagnostic. Bind executeRead to one eToro MCP connection.
 * The clock returns UTC epoch milliseconds. A complete run means both sources
 * were measured. Even a within_30s rate is never trade or session evidence.
 */
async function probeEtoroRates(executeRead, instrumentIds, clock = Date.now) {
  const sources = [];
  const held = {status: "held", sources};
  if (!Array.isArray(instrumentIds) || !instrumentIds.length || instrumentIds.length > 100)
    return held;
  const ids = [...instrumentIds];
  if (ids.some(id => !Number.isSafeInteger(id) || id <= 0) || new Set(ids).size !== ids.length)
    return held;

  function sourceAgeMs(date, source, receipt) {
    // v2 getRates.date is documented UTC even when the suffix is absent.
    // Reject invalid calendar days that Date.parse would silently normalize.
    const parts = typeof date === "string" &&
      /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z?)$/.exec(date);
    if (!parts || (source === "v1" && !parts[3])) throw Error();
    const whole = Date.parse(parts[1] + "Z");
    if (new Date(whole).toISOString() !== parts[1] + ".000Z") throw Error();
    // Preserve sub-millisecond fractions, including future times in this ms.
    const nanos = Number((parts[2] || "").padEnd(9, "0"));
    return ((receipt - whole) * 1e6 - nanos) / 1e6;
  }

  const routes = [
    ["v2", "/api/v2/market-data/rates", "results", "instrumentId"],
    ["v1", "/api/v1/market-data/instruments/rates", "rates", "instrumentID"],
  ];
  let previous = 0;
  try {
    for (const [source, path, list, key] of routes) {
      const start = clock();
      if (!Number.isSafeInteger(start) || start < previous) return held;
      const reply = await executeRead({path, query: {instrumentIds: ids.join(",")}});
      const receipt = clock();
      if (!Number.isSafeInteger(receipt) || receipt < start) return held;
      previous = receipt;
      if (reply.isError || (reply.resultType && reply.resultType !== "complete")) return held;
      let envelope = reply.structuredContent;
      if (envelope == null) {
        if (reply.content?.length !== 1 || reply.content[0].type !== "text") return held;
        envelope = JSON.parse(reply.content[0].text);
      }
      if (envelope.statusCode !== 200 || envelope.error || envelope.isSuccess !== true ||
          envelope.bodyTruncated !== false) return held;
      const body = typeof envelope.body === "string" ? JSON.parse(envelope.body) : envelope.body;
      const rows = body[list];
      if (!Array.isArray(rows) || rows.length !== ids.length) return held;
      const byId = new Map(rows.map(row => [row[key], row]));
      if (!ids.every(id => byId.has(id))) return held;
      const rates = ids.map(instrumentId => {
        const row = byId.get(instrumentId);
        const age = sourceAgeMs(row.date, source, receipt);
        const realtime = row.quoteType === "realtime" || (source === "v1" && !("quoteType" in row));
        const status = realtime && age >= 0 && age <= 30000 ? "within_30s" : "held";
        return {instrumentId, sourceAgeMs: age, status};
      });
      sources.push({source, rttMs: receipt - start, rates});
      const remaining = envelope.rateLimitRemaining;
      if (source === "v2" && (envelope.retryAfterSeconds > 0 ||
          (remaining != null && (!Number.isInteger(remaining) || remaining <= 1)))) return held;
    }
    return {status: "complete", sources};
  } catch {
    return held; // Never expose upstream text, retry or fall back on a failed read.
  }
}

if (typeof module !== "undefined") module.exports = {probeEtoroRates};
