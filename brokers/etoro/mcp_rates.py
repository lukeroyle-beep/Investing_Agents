"""Manual Demo quote sourced only from the eToro real-time instrument rates route."""
from datetime import timedelta
from decimal import Decimal
import json

from brokers.etoro.connector import instant, number
from brokers.etoro.schemas import _pnl_timestamp, exact_datetime_epoch_seconds
from execution.domain import payload_hash
from risk.pretrade import QuoteEvidence

V1_RATES = "/api/v1/market-data/instruments/rates"
V2_RATES = "/api/v2/market-data/rates"


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous_mcp_rate")
    return obj


def instrument_quote(receipt, instrument_id, internal_id, now):
    """Reparse the raw receipt. V1 has an explicit UTC date and priceRateID.

    eToro documents getMarketDataInstrumentsRates as real-time. Unlike getRates,
    the wire format does not normally include a quoteType. Never infer freshness
    from the route, transport time, a different instrument or an earlier read.
    """
    try:
        if (receipt["tool"] != "etoro_execute_read" or receipt["arguments"] != {
                "path": V1_RATES, "query": {"instrumentIds": str(instrument_id)}}):
            raise ValueError
        start = instant(receipt["request_started_at"], "rate_request")
        end = instant(receipt["response_received_at"], "rate_receipt")
        if not timedelta(0) <= end - start <= timedelta(seconds=10) or end > now:
            raise ValueError
        reply = receipt["result"]
        part, = reply["content"]
        if (reply.get("isError") or reply.get("error") or reply.get("resultType", "complete") != "complete"
                or part["type"] != "text"):
            raise ValueError
        envelope = json.loads(part["text"], object_pairs_hook=_unique)
        if (envelope.get("error") or envelope["statusCode"] != 200 or envelope["isSuccess"] is not True
                or envelope["bodyTruncated"] is not False or not isinstance(envelope["body"], str)):
            raise ValueError
        rates = json.loads(envelope["body"], parse_float=Decimal, object_pairs_hook=_unique)
        rate, = rates["rates"]
        if (type(rate["instrumentID"]) is not int or rate["instrumentID"] != instrument_id
                or type(rate["priceRateID"]) is not int or rate["priceRateID"] <= 0
                or ("quoteType" in rate and rate["quoteType"] != "realtime")
                or any(rate[k] != "USD" for k in ("currency", "quoteCurrency") if k in rate)
                or not rate["date"].endswith("Z")):
            raise ValueError
        stamp, epoch = _pnl_timestamp(rate["date"])
        quote = QuoteEvidence(payload_hash(rates), internal_id, instant(stamp, "rate_time"),
                              number(rate["bid"], "bid"), number(rate["ask"], "ask"), True)
    except (ValueError, KeyError, IndexError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("complete_exact_v1_instrument_rate_required") from exc
    if epoch > exact_datetime_epoch_seconds(end) or not 0 <= exact_datetime_epoch_seconds(now) - epoch <= 30:
        raise ValueError("rate_source_time_stale_or_future")
    return quote, {"quote_type": rate.get("quoteType"), "rate_path": V1_RATES,
                   "quote_id": quote.quote_id, "quote_source_at": stamp,
                   "quote_received_at": receipt["response_received_at"], "rate_receipt": receipt,
                   "rate_time_basis": "getMarketDataInstrumentsRates.date_explicit_UTC"}
