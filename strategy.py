import math

from instruments import get_lot_size, nearest_expiry
from api_client import fetch_option_chain


def num(value, default=0.0):
    try:
        if value is None:
            return default

        value = str(value).replace(",", "").strip()

        if not value:
            return default

        result = float(value)

        if math.isnan(result):
            return default

        return result

    except Exception:
        return default


def quote_value(quote, *keys):
    for key in keys:
        if quote.get(key) is not None:
            return num(quote.get(key))

    return 0.0


def underlying_signal(quote):
    ltp = quote_value(
        quote,
        "live_price",
        "ltp",
        "last_price",
    )

    if ltp <= 0:
        return None

    change = quote_value(
        quote,
        "day_change_percentage",
        "change_percentage",
        "percent_change",
    )

    open_price = quote_value(
        quote,
        "open",
        "day_open",
    )

    high = quote_value(
        quote,
        "high",
        "day_high",
    )

    low = quote_value(
        quote,
        "low",
        "day_low",
    )

    volume = quote_value(
        quote,
        "volume",
    )

    trend = max(
        -1.0,
        min(1.0, change / 2.0),
    )

    if high > low:
        range_score = (
            ((ltp - low) / (high - low)) * 2
        ) - 1
    else:
        range_score = 0.0

    if open_price > 0:
        open_score = (
            (ltp - open_price) / open_price
        ) * 20
    else:
        open_score = 0.0

    range_score = max(
        -1.0,
        min(1.0, range_score),
    )

    open_score = max(
        -1.0,
        min(1.0, open_score),
    )

    direction_score = (
        0.45 * trend
        + 0.35 * range_score
        + 0.20 * open_score
    )

    direction = (
        "CE"
        if direction_score >= 0
        else "PE"
    )

    volume_quality = min(
        1.0,
        math.log10(volume + 1) / 7.0,
    )

    strength = abs(direction_score)

    score = (
        50
        + strength * 38
        + volume_quality * 12
    )

    return {
        "ltp": ltp,
        "change": change,
        "volume": volume,
        "direction": direction,
        "strength": strength,
        "base_score": min(
            100.0,
            max(0.0, score),
        ),
    }


def leg(strike_data, option_type):
    if not isinstance(strike_data, dict):
        return {}

    value = strike_data.get(
        option_type.lower(),
        {},
    )

    return value if isinstance(value, dict) else {}


def leg_num(leg_data, *keys):
    for key in keys:
        if leg_data.get(key) is not None:
            return num(leg_data.get(key))

    return 0.0


def delta(leg_data):
    greeks = leg_data.get("greeks", {})

    if not isinstance(greeks, dict):
        return 0.0

    return abs(num(greeks.get("delta")))


def choose_option(
    strikes,
    underlying_ltp,
    option_type,
    capital,
    lot_size,
    base_score,
):
    if not strikes or underlying_ltp <= 0:
        return None

    strike_values = sorted(strikes.keys())

    atm = min(
        strike_values,
        key=lambda strike: abs(
            strike - underlying_ltp
        ),
    )

    nearby = sorted(
        strike_values,
        key=lambda strike: abs(
            strike - atm
        ),
    )[:13]

    best = None

    for strike in nearby:
        option = leg(
            strikes[strike],
            option_type,
        )

        if not option:
            continue

        premium = leg_num(
            option,
            "last_price",
            "live_price",
            "ltp",
        )

        if premium <= 0:
            continue

        oi = leg_num(
            option,
            "oi",
            "open_interest",
        )

        previous_oi = leg_num(
            option,
            "previous_oi",
            "prev_oi",
        )

        oi_change = oi - previous_oi

        volume = leg_num(
            option,
            "volume",
        )

        iv = leg_num(
            option,
            "iv",
            "implied_volatility",
        )

        option_delta = delta(option)

        bid = leg_num(
            option,
            "top_bid_price",
            "best_bid_price",
        )

        ask = leg_num(
            option,
            "top_ask_price",
            "best_ask_price",
        )

        if bid > 0 and ask >= bid:
            spread = (ask - bid) / ask
        else:
            spread = 0.20

        total_cost = premium * lot_size

        if total_cost > capital:
            continue

        delta_quality = max(
            0.0,
            1.0 - abs(option_delta - 0.50) / 0.50,
        )

        flow_quality = (
            0.40 if oi_change > 0 else 0.0
        )

        volume_quality = min(
            0.30,
            math.log10(volume + 1) / 8.0,
        )

        atm_quality = max(
            0.0,
            1.0
            - abs(strike - atm)
            / max(atm, 1)
            * 20,
        )

        spread_quality = max(
            0.0,
            1.0 - spread * 5,
        )

        iv_penalty = min(
            0.25,
            max(0.0, iv - 40) / 100,
        )

        option_quality = (
            0.35 * delta_quality
            + 0.35 * flow_quality
            + 0.15 * volume_quality
            + 0.10 * atm_quality
            + 0.05 * spread_quality
            - iv_penalty
        )

        score = (
            0.65 * base_score
            + 35 * option_quality
        )

        if option_delta < 0.18:
            score -= 6

        if spread > 0.15:
            score -= 6

        candidate = {
            "strike": strike,
            "direction": option_type,
            "premium": premium,
            "lot_size": lot_size,
            "total_cost": total_cost,
            "oi": oi,
            "oi_change": oi_change,
            "volume": volume,
            "iv": iv,
            "delta": option_delta,
            "score": max(0.0, score),
            "security_id": str(
                option.get("security_id", "")
            ),
        }

        if best is None or candidate["score"] > best["score"]:
            best = candidate

    return best


def levels(option):
    entry = num(option["premium"])
    iv = num(option.get("iv"))
    score = num(option.get("score"))

    stop_percentage = (
        0.15
        + min(0.10, iv / 1000)
        - min(0.06, max(0.0, (score - 60) / 500))
    )

    stop_percentage = max(
        0.10,
        min(0.25, stop_percentage),
    )

    stop_loss = entry * (
        1 - stop_percentage
    )

    risk = entry - stop_loss

    target_one = entry + risk * 1.35
    target_two = entry + risk * 2.20

    return {
        "entry": entry,
        "stop_loss": stop_loss,
        "target_one": target_one,
        "target_two": target_two,
        "risk_reward": (
            (target_one - entry) / risk
            if risk > 0
            else 0.0
        ),
    }


def analyze(
    token,
    symbol_name,
    equity_security_id,
    quote,
    fno_df,
    capital,
):
    signal = underlying_signal(quote)

    if signal is None:
        return None, None, "Quote available nahi hai"

    if signal["strength"] < 0.05:
        return None, None, "Momentum weak hai"

    expiry = nearest_expiry(
        fno_df,
        symbol_name,
    )

    if not expiry:
        return None, None, "Expiry nahi mili"

    underlying_ltp, strikes, error = fetch_option_chain(
        token,
        equity_security_id,
        expiry,
    )

    if error:
        return None, None, error

    if underlying_ltp <= 0:
        underlying_ltp = signal["ltp"]

    option_type = signal["direction"]

    lot_size = get_lot_size(
        fno_df,
        symbol_name,
        option_type,
        min(strikes.keys()),
        expiry,
    )

    selected = choose_option(
        strikes=strikes,
        underlying_ltp=underlying_ltp,
        option_type=option_type,
        capital=capital,
        lot_size=lot_size,
        base_score=signal["base_score"],
    )

    if selected is None:
        return None, None, "Capital ke andar option nahi mila"

    actual_lot_size = get_lot_size(
        fno_df,
        symbol_name,
        selected["direction"],
        selected["strike"],
        expiry,
    )

    if (
        selected["premium"]
        * actual_lot_size
        > capital
    ):
        return None, None, "Lot size ke saath capital kam hai"

    selected["lot_size"] = actual_lot_size
    selected["total_cost"] = (
        selected["premium"]
        * actual_lot_size
    )

    selected.update(levels(selected))

    final_score = (
        0.72 * selected["score"]
        + 0.28 * signal["base_score"]
    )

    if final_score < 53:
        return None, None, "Strong signal nahi hai"

    selected.update(
        {
            "symbol_name": symbol_name,
            "expiry": expiry,
            "underlying_ltp": underlying_ltp,
            "probability_score": min(
                100.0,
                final_score,
            ),
        }
    )

    return selected, strikes, ""
