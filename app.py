import io
import math
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh


# =========================================================
# BASIC CONFIGURATION
# =========================================================

st.set_page_config(
    page_title="IND F&O Option Scanner",
    page_icon="📈",
    layout="wide",
)

BASE_URL = "https://api.indstocks.com"
IST = ZoneInfo("Asia/Kolkata")
FORMULA_NAME = "Full-Universe Momentum Flow Engine"

st.markdown(
    """
    <style>
    .main-title {
        font-size: 32px;
        font-weight: 800;
        color: #075985;
    }

    .best-box {
        border: 2px solid #0891b2;
        border-radius: 14px;
        padding: 18px;
        background: #ecfeff;
        margin-top: 12px;
        margin-bottom: 20px;
    }

    .value {
        font-size: 21px;
        font-weight: 700;
        color: #0f172a;
    }

    .label {
        font-size: 13px;
        color: #475569;
    }

    .small-note {
        font-size: 13px;
        color: #475569;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# =========================================================
# SESSION STATE
# =========================================================

STATE_DEFAULTS = {
    "token": "",
    "logged_in": False,
    "instruments": None,
    "universe": None,
    "best_result": None,
    "best_chain": None,
    "top_results": [],
    "search_result": None,
    "search_chain": None,
    "scan_message": "",
    "last_scan": "",
}

for key, value in STATE_DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = value


# =========================================================
# GENERAL HELPERS
# =========================================================

def now_ist():
    return datetime.now(IST)


def clean_text(value):
    if value is None:
        return ""

    text = str(value).upper().strip()

    if text in {"NAN", "NONE", "NULL"}:
        return ""

    text = re.sub(r"[^A-Z0-9]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    return text


def compact_text(value):
    return clean_text(value).replace(" ", "")


def number(value, default=0.0):
    try:
        if value is None:
            return default

        if isinstance(value, str):
            value = value.replace(",", "").strip()

        if value == "":
            return default

        result = float(value)

        if math.isnan(result) or math.isinf(result):
            return default

        return result

    except Exception:
        return default


def money(value):
    return f"₹{number(value):,.2f}"


def percentage(value):
    return f"{number(value):.2f}%"


def first_column(df, possible_names):
    for name in possible_names:
        if name in df.columns:
            return name
    return None


def authorization_error(response):
    if response is None:
        return False

    if response.status_code in (401, 403):
        return True

    if response.status_code == 400:
        text = response.text.lower()
        return "author" in text or "token" in text

    return False


def clear_login():
    st.session_state.token = ""
    st.session_state.logged_in = False
    st.session_state.instruments = None
    st.session_state.universe = None
    st.session_state.best_result = None
    st.session_state.best_chain = None
    st.session_state.top_results = []
    st.session_state.search_result = None
    st.session_state.search_chain = None


def expire_token():
    clear_login()
    st.error("Token expire ho gaya, naya token dalo")


def read_json(response):
    try:
        return response.json()
    except Exception:
        return {}


# =========================================================
# API HELPERS
# =========================================================

def api_get(path, token, params=None, timeout=45, attempts=3):
    """
    Har request me Authorization token direct bheja jaata hai.
    429 par controlled retry hota hai.
    """
    headers = {
        "Authorization": token,
        "Accept": "application/json",
    }

    url = f"{BASE_URL}{path}"
    last_response = None

    for attempt in range(attempts):
        try:
            response = requests.get(
                url,
                headers=headers,
                params=params,
                timeout=timeout,
            )

            last_response = response

            if authorization_error(response):
                return response

            if response.status_code == 429:
                time.sleep(1.5 + attempt * 1.5)
                continue

            if response.status_code >= 500:
                time.sleep(1.0 + attempt)
                continue

            return response

        except requests.RequestException:
            if attempt < attempts - 1:
                time.sleep(1.0 + attempt)
            else:
                return None

    return last_response


@st.cache_data(ttl=3600, show_spinner=False)
def download_instruments(token):
    """
    Instruments raw CSV ke form me aate hain.
    Token cache key ka part hai, isliye kisi doosre token ka data mix nahi hoga.
    """
    output = {}

    for source in ["equity", "fno", "index"]:
        response = api_get(
            "/market/instruments",
            token,
            params={"source": source},
            timeout=90,
            attempts=3,
        )

        if response is None:
            raise RuntimeError(f"{source} instruments data nahi mila")

        if authorization_error(response):
            raise PermissionError("AUTH_ERROR")

        if response.status_code != 200:
            raise RuntimeError(f"{source} instruments load nahi hue")

        try:
            df = pd.read_csv(io.StringIO(response.text))
        except Exception as exc:
            raise RuntimeError(
                f"{source} CSV read nahi hua: {exc}"
            )

        df.columns = [
            str(column).strip().upper()
            for column in df.columns
        ]

        output[source] = df

    return output


def quote_data(payload):
    if not isinstance(payload, dict):
        return {}

    data = payload.get("data", {})

    if not isinstance(data, dict):
        return {}

    result = {}

    for key, value in data.items():
        if not isinstance(value, dict):
            continue

        clean_key = str(key).replace("NSE_", "").strip()
        result[clean_key] = value

    return result


def fetch_cash_quotes(token, security_ids):
    """
    Full quotes endpoint 1000 tak scrip codes support karta hai.
    Safety ke liye 500 ke batches use kiye gaye hain.
    """
    clean_ids = []

    for security_id in security_ids:
        value = str(security_id).strip()

        if value and value not in clean_ids:
            clean_ids.append(value)

    all_quotes = {}

    for start in range(0, len(clean_ids), 500):
        batch = clean_ids[start:start + 500]

        scrip_codes = ",".join(
            f"NSE_{security_id}"
            for security_id in batch
        )

        response = api_get(
            "/market/quotes/full",
            token,
            params={"scrip-codes": scrip_codes},
            timeout=60,
            attempts=3,
        )

        if response is None:
            continue

        if authorization_error(response):
            raise PermissionError("AUTH_ERROR")

        if response.status_code != 200:
            continue

        all_quotes.update(
            quote_data(read_json(response))
        )

    return all_quotes


def fetch_option_chain(token, security_id, expiry):
    response = api_get(
        "/market/option-chain",
        token,
        params={
            "exchange": "NSE",
            "segment": "EQUITY",
            "underlying-scrip": str(security_id),
            "expiry": expiry,
            "strike_count": "15",
        },
        timeout=45,
        attempts=3,
    )

    if response is None:
        return None, {}, "Option chain data nahi mila"

    if authorization_error(response):
        raise PermissionError("AUTH_ERROR")

    if response.status_code == 429:
        return None, {}, "Rate limit aa gaya, dobara try karo"

    if response.status_code != 200:
        payload = read_json(response)
        message = (
            payload.get("debug_info")
            or payload.get("message")
            or payload.get("error")
            or "Option chain available nahi hai"
        )
        return None, {}, str(message)

    payload = read_json(response)
    data = payload.get("data", {})

    if not isinstance(data, dict):
        return None, {}, "Option chain empty hai"

    underlying_ltp = number(
        data.get("underlying_ltp")
        or data.get("underlyingLtp")
        or data.get("ltp")
    )

    raw_strikes = data.get("strikes", {})

    if not isinstance(raw_strikes, dict):
        return None, {}, "Strike data nahi mila"

    strikes = {}

    for strike_key, strike_data in raw_strikes.items():
        try:
            strike = float(strike_key)
        except Exception:
            continue

        if isinstance(strike_data, dict):
            strikes[strike] = strike_data

    if not strikes:
        return None, {}, "Option chain empty hai"

    return underlying_ltp, dict(sorted(strikes.items())), ""


# =========================================================
# INSTRUMENT MAPPING
# =========================================================

def equity_aliases(row):
    aliases = []

    possible_columns = [
        "SYMBOL_NAME",
        "TRADING_SYMBOL",
        "SYMBOL",
        "SHORT_NAME",
        "SECURITY_NAME",
        "DISPLAY_NAME",
    ]

    for column in possible_columns:
        if column in row.index:
            value = clean_text(row.get(column))

            if value:
                aliases.append(value)

    expanded = []

    for alias in aliases:
        expanded.append(alias)

        # Legal suffix mismatch fix:
        # SWIGGY LIMITED, SWIGGY LTD, SWIGGY sab match ho sakte hain.
        without_suffix = re.sub(
            r"\b(LIMITED|LTD|CORPORATION|CORP|INDIA|IND)\b",
            "",
            alias,
        )

        without_suffix = clean_text(without_suffix)

        if without_suffix:
            expanded.append(without_suffix)

    return list(dict.fromkeys(expanded))


def build_equity_lookup(equity_df):
    lookup = {}

    security_column = first_column(
        equity_df,
        ["SECURITY_ID", "SECURITYID"],
    )

    exchange_column = first_column(
        equity_df,
        ["EXCH", "EXCHANGE"],
    )

    if security_column is None:
        return lookup

    for _, row in equity_df.iterrows():
        exchange = (
            clean_text(row.get(exchange_column))
            if exchange_column
            else "NSE"
        )

        if exchange and exchange not in {"NSE", "NSE EQ", "NSE EQUITY"}:
            continue

        security_id = str(
            row.get(security_column, "")
        ).strip()

        if not security_id or security_id.lower() == "nan":
            continue

        for alias in equity_aliases(row):
            lookup[alias] = security_id
            lookup[compact_text(alias)] = security_id

    return lookup


def resolve_equity_id(symbol_name, equity_lookup):
    original = clean_text(symbol_name)
    compact = compact_text(symbol_name)

    if original in equity_lookup:
        return equity_lookup[original]

    if compact in equity_lookup:
        return equity_lookup[compact]

    # Controlled fuzzy matching
    candidates = []

    for key, security_id in equity_lookup.items():
        key_clean = clean_text(key)

        if len(compact) >= 4:
            if compact in compact_text(key_clean):
                candidates.append((len(key_clean), security_id))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    return None


def build_fno_universe(instruments):
    equity_df = instruments.get("equity", pd.DataFrame())
    fno_df = instruments.get("fno", pd.DataFrame())

    if equity_df.empty or fno_df.empty:
        return pd.DataFrame()

    equity_lookup = build_equity_lookup(equity_df)

    fno_symbol_column = first_column(
        fno_df,
        [
            "SYMBOL_NAME",
            "UNDERLYING_SYMBOL",
            "UNDERLYING",
            "SYMBOL",
            "TRADING_SYMBOL",
        ],
    )

    if fno_symbol_column is None:
        return pd.DataFrame()

    rows = []

    for symbol in fno_df[fno_symbol_column].dropna().unique():
        symbol = str(symbol).strip()

        if not symbol:
            continue

        security_id = resolve_equity_id(
            symbol,
            equity_lookup,
        )

        if not security_id:
            continue

        rows.append(
            {
                "symbol_name": symbol,
                "search_name": clean_text(symbol),
                "security_id": str(security_id),
            }
        )

    universe = pd.DataFrame(rows)

    if universe.empty:
        return universe

    universe = universe.drop_duplicates(
        subset=["security_id"]
    )

    return universe.reset_index(drop=True)


def find_stock(universe, search_value):
    query = clean_text(search_value)
    compact_query = compact_text(search_value)

    if not query:
        return None

    exact = universe[
        universe["search_name"].map(
            lambda value: (
                clean_text(value) == query
                or compact_text(value) == compact_query
            )
        )
    ]

    if not exact.empty:
        return exact.iloc[0]

    partial = universe[
        universe["search_name"].map(
            lambda value: (
                compact_query in compact_text(value)
                or compact_text(value) in compact_query
            )
        )
    ]

    if not partial.empty:
        return partial.iloc[0]

    return None


# =========================================================
# F&O DATA HELPERS
# =========================================================

def fno_rows_for_symbol(fno_df, symbol_name):
    symbol_column = first_column(
        fno_df,
        [
            "SYMBOL_NAME",
            "UNDERLYING_SYMBOL",
            "UNDERLYING",
            "SYMBOL",
            "TRADING_SYMBOL",
        ],
    )

    if symbol_column is None:
        return pd.DataFrame()

    target = compact_text(symbol_name)

    mask = fno_df[symbol_column].astype(str).map(
        lambda value: compact_text(value) == target
    )

    result = fno_df.loc[mask].copy()

    if not result.empty:
        return result

    # Fallback for suffix mismatch
    mask = fno_df[symbol_column].astype(str).map(
        lambda value: (
            target in compact_text(value)
            or compact_text(value) in target
        )
    )

    return fno_df.loc[mask].copy()


def expiry_to_date(value):
    parsed = pd.to_datetime(
        value,
        errors="coerce",
        dayfirst=False,
    )

    if pd.isna(parsed):
        parsed = pd.to_datetime(
            value,
            errors="coerce",
            dayfirst=True,
        )

    return parsed


def nearest_expiry(fno_df, symbol_name):
    rows = fno_rows_for_symbol(
        fno_df,
        symbol_name,
    )

    if rows.empty:
        return None

    expiry_column = first_column(
        rows,
        ["EXPIRY_DATE", "EXPIRY"],
    )

    if expiry_column is None:
        return None

    today = now_ist().date()
    dates = []

    for value in rows[expiry_column].dropna().unique():
        parsed = expiry_to_date(value)

        if pd.isna(parsed):
            continue

        expiry_date = parsed.date()

        if expiry_date >= today:
            dates.append(expiry_date)

    if not dates:
        return None

    return min(dates).strftime("%Y-%m-%d")


def lot_size_for_option(
    fno_df,
    symbol_name,
    direction,
    strike,
    expiry,
):
    rows = fno_rows_for_symbol(
        fno_df,
        symbol_name,
    )

    if rows.empty:
        return 1.0

    option_column = first_column(
        rows,
        ["OPTION_TYPE", "OPTION"],
    )

    strike_column = first_column(
        rows,
        ["STRIKE_PRICE", "STRIKE"],
    )

    expiry_column = first_column(
        rows,
        ["EXPIRY_DATE", "EXPIRY"],
    )

    lot_column = first_column(
        rows,
        ["LOT_UNITS", "LOT_SIZE"],
    )

    if lot_column is None:
        return 1.0

    filtered = rows.copy()

    if option_column:
        filtered = filtered[
            filtered[option_column]
            .astype(str)
            .str.upper()
            .str.strip()
            .eq(direction)
        ]

    if strike_column and not filtered.empty:
        strike_values = pd.to_numeric(
            filtered[strike_column],
            errors="coerce",
        )

        filtered = filtered[
            (strike_values - float(strike)).abs() <= 0.01
        ]

    if expiry_column and not filtered.empty:
        expiry_values = pd.to_datetime(
            filtered[expiry_column],
            errors="coerce",
            dayfirst=False,
        )

        target_expiry = pd.to_datetime(
            expiry,
            errors="coerce",
        )

        if not pd.isna(target_expiry):
            filtered = filtered[
                expiry_values.dt.date == target_expiry.date()
            ]

    if filtered.empty:
        return 1.0

    return max(
        1.0,
        number(filtered.iloc[0].get(lot_column), 1.0),
    )


# =========================================================
# QUOTE AND OPTION FORMULA
# =========================================================

def quote_value(quote, *keys):
    for key in keys:
        if key in quote and quote.get(key) is not None:
            return number(quote.get(key))

    return 0.0


def underlying_signal(quote):
    ltp = quote_value(
        quote,
        "live_price",
        "ltp",
        "last_price",
    )

    day_change = quote_value(
        quote,
        "day_change_percentage",
        "change_percentage",
        "percent_change",
    )

    volume = quote_value(
        quote,
        "volume",
    )

    day_open = quote_value(
        quote,
        "day_open",
        "open",
    )

    day_high = quote_value(
        quote,
        "day_high",
        "high",
    )

    day_low = quote_value(
        quote,
        "day_low",
        "low",
    )

    previous_close = quote_value(
        quote,
        "prev_close",
        "previous_close",
    )

    if ltp <= 0:
        return None

    trend = max(-1.0, min(1.0, day_change / 2.0))

    if day_high > day_low:
        range_position = (
            ((ltp - day_low) / (day_high - day_low)) * 2
        ) - 1
        range_position = max(-1.0, min(1.0, range_position))
    else:
        range_position = 0.0

    if day_open > 0:
        open_move = (
            ((ltp - day_open) / day_open) * 20
        )
        open_move = max(-1.0, min(1.0, open_move))
    else:
        open_move = 0.0

    if previous_close > 0:
        gap_move = (
            ((ltp - previous_close) / previous_close) * 20
        )
        gap_move = max(-1.0, min(1.0, gap_move))
    else:
        gap_move = 0.0

    volume_quality = min(
        1.0,
        math.log10(volume + 1) / 7.0,
    )

    directional_score = (
        0.38 * trend
        + 0.27 * range_position
        + 0.20 * open_move
        + 0.15 * gap_move
    )

    strength = abs(directional_score)

    direction = (
        "CE"
        if directional_score >= 0
        else "PE"
    )

    score = (
        50
        + strength * 38
        + volume_quality * 12
    )

    return {
        "ltp": ltp,
        "day_change": day_change,
        "volume": volume,
        "direction": direction,
        "directional_score": directional_score,
        "strength": strength,
        "base_score": max(0.0, min(100.0, score)),
    }


def option_leg(strike_data, option_type):
    if not isinstance(strike_data, dict):
        return {}

    keys = [
        option_type.lower(),
        option_type.upper(),
        "call" if option_type == "CE" else "put",
        "CALL" if option_type == "CE" else "PUT",
    ]

    for key in keys:
        value = strike_data.get(key)

        if isinstance(value, dict):
            return value

    return {}


def leg_number(leg, *keys):
    for key in keys:
        if key in leg and leg.get(key) is not None:
            return number(leg.get(key))

    return 0.0


def greek(leg, name):
    greeks = leg.get("greeks", {})

    if not isinstance(greeks, dict):
        return 0.0

    return number(greeks.get(name))


def choose_option(
    strikes,
    underlying_ltp,
    direction,
    capital,
    lot_size,
    base_score,
):
    if not strikes or underlying_ltp <= 0:
        return None

    strike_values = sorted(strikes.keys())

    atm_strike = min(
        strike_values,
        key=lambda strike: abs(strike - underlying_ltp),
    )

    nearby = sorted(
        strike_values,
        key=lambda strike: abs(strike - atm_strike),
    )[:11]

    best = None

    for strike in nearby:
        strike_data = strikes.get(strike, {})
        leg = option_leg(strike_data, direction)

        if not leg:
            continue

        premium = leg_number(
            leg,
            "last_price",
            "live_price",
            "ltp",
        )

        if premium <= 0:
            continue

        oi = leg_number(
            leg,
            "oi",
            "open_interest",
        )

        previous_oi = leg_number(
            leg,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )

        oi_change = oi - previous_oi

        volume = leg_number(
            leg,
            "volume",
        )

        iv = leg_number(
            leg,
            "iv",
            "implied_volatility",
        )

        delta = abs(greek(leg, "delta"))
        gamma = abs(greek(leg, "gamma"))

        bid = leg_number(
            leg,
            "top_bid_price",
            "best_bid_price",
            "bid_price",
        )

        ask = leg_number(
            leg,
            "top_ask_price",
            "best_ask_price",
            "ask_price",
        )

        if bid > 0 and ask > 0 and ask >= bid:
            spread_ratio = (ask - bid) / ask
        else:
            spread_ratio = 0.20

        total_cost = premium * lot_size

        if total_cost > capital:
            continue

        delta_quality = max(
            0.0,
            1.0 - abs(delta - 0.50) / 0.50,
        )

        oi_quality = (
            0.35
            if oi_change > 0
            else 0.0
        )

        volume_quality = min(
            0.30,
            math.log10(volume + 1) / 8.0,
        )

        oi_size_quality = min(
            0.20,
            math.log10(oi + 1) / 10.0,
        )

        distance_quality = max(
            0.0,
            1.0
            - abs(strike - atm_strike)
            / max(abs(atm_strike), 1)
            * 20,
        )

        liquidity_quality = max(
            0.0,
            1.0 - spread_ratio * 5,
        )

        iv_penalty = min(
            0.25,
            max(0.0, iv - 40) / 100,
        )

        option_quality = (
            0.34 * delta_quality
            + 0.30 * oi_quality
            + 0.18 * volume_quality
            + 0.08 * oi_size_quality
            + 0.07 * distance_quality
            + 0.03 * liquidity_quality
            - iv_penalty
        )

        final_score = (
            0.64 * base_score
            + 36 * option_quality
        )

        if delta < 0.18 or delta > 0.82:
            final_score -= 7

        if spread_ratio > 0.15:
            final_score -= 7

        candidate = {
            "strike": strike,
            "direction": direction,
            "premium": premium,
            "lot_size": lot_size,
            "total_cost": total_cost,
            "oi": oi,
            "previous_oi": previous_oi,
            "oi_change": oi_change,
            "volume": volume,
            "iv": iv,
            "delta": delta,
            "gamma": gamma,
            "bid": bid,
            "ask": ask,
            "spread_ratio": spread_ratio,
            "score": max(0.0, final_score),
            "security_id": str(
                leg.get("security_id")
                or leg.get("SECURITY_ID")
                or ""
            ),
            "trading_symbol": str(
                leg.get("trading_symbol")
                or leg.get("TRADING_SYMBOL")
                or ""
            ),
        }

        if best is None or candidate["score"] > best["score"]:
            best = candidate

    return best


def trade_levels(option):
    entry = number(option["premium"])
    iv = number(option.get("iv"))
    score = number(option.get("score"))

    volatility_adjustment = min(
        0.10,
        max(0.0, iv / 1000),
    )

    conviction_adjustment = min(
        0.06,
        max(0.0, (score - 60) / 500),
    )

    stop_percent = (
        0.15
        + volatility_adjustment
        - conviction_adjustment
    )

    stop_percent = max(
        0.10,
        min(0.25, stop_percent),
    )

    stop_loss = entry * (1 - stop_percent)
    risk = entry - stop_loss

    target_one_multiple = (
        1.25
        + min(0.50, max(0.0, (score - 60) / 80))
    )

    target_two_multiple = target_one_multiple + 0.85

    target_one = entry + risk * target_one_multiple
    target_two = entry + risk * target_two_multiple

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


# =========================================================
# STOCK ANALYSIS
# =========================================================

def analyze_stock(
    token,
    symbol_name,
    security_id,
    quote,
    fno_df,
    capital,
):
    signal = underlying_signal(quote)

    if signal is None:
        return None, None, "Underlying quote available nahi hai"

    # Weak trend ko reject karte hain, lekin threshold pehle se loose hai.
    if signal["strength"] < 0.055:
        return None, None, "Trend weak hai"

    expiry = nearest_expiry(
        fno_df,
        symbol_name,
    )

    if not expiry:
        return None, None, "Nearest expiry nahi mili"

    underlying_ltp, strikes, error = fetch_option_chain(
        token,
        security_id,
        expiry,
    )

    if error:
        return None, None, error

    if underlying_ltp <= 0:
        underlying_ltp = signal["ltp"]

    rough_lot_size = 1.0

    rough_option = choose_option(
        strikes=strikes,
        underlying_ltp=underlying_ltp,
        direction=signal["direction"],
        capital=capital,
        lot_size=rough_lot_size,
        base_score=signal["base_score"],
    )

    if rough_option is None:
        return None, None, "Capital ke andar option nahi mila"

    actual_lot_size = lot_size_for_option(
        fno_df=fno_df,
        symbol_name=symbol_name,
        direction=rough_option["direction"],
        strike=rough_option["strike"],
        expiry=expiry,
    )

    if rough_option["premium"] * actual_lot_size > capital:
        return None, None, "Lot ke saath option capital se bahar hai"

    rough_option["lot_size"] = actual_lot_size
    rough_option["total_cost"] = (
        rough_option["premium"] * actual_lot_size
    )

    levels = trade_levels(rough_option)
    rough_option.update(levels)

    final_score = (
        0.72 * rough_option["score"]
        + 0.28 * signal["base_score"]
    )

    # Practical filter, over-strict nahi.
    if final_score < 55:
        return None, None, "Signal abhi strong nahi hai"

    rough_option.update(
        {
            "symbol_name": symbol_name,
            "underlying_security_id": str(security_id),
            "expiry": expiry,
            "underlying_ltp": underlying_ltp,
            "underlying_day_change": signal["day_change"],
            "underlying_volume": signal["volume"],
            "probability_score": min(
                100.0,
                max(0.0, final_score),
            ),
        }
    )

    return rough_option, strikes, ""


# =========================================================
# DISPLAY HELPERS
# =========================================================

def result_row(result):
    return {
        "Stock": result["symbol_name"],
        "Buy": result["direction"],
        "Strike": result["strike"],
        "Expiry": result["expiry"],
        "Entry": money(result["entry"]),
        "Stop Loss": money(result["stop_loss"]),
        "Target 1": money(result["target_one"]),
        "Target 2": money(result["target_two"]),
        "Lot": int(result["lot_size"])
        if float(result["lot_size"]).is_integer()
        else result["lot_size"],
        "Paisa": money(result["total_cost"]),
        "R:R": f"1:{result['risk_reward']:.2f}",
        "Score": percentage(result["probability_score"]),
    }


def reasons(result):
    direction_reason = (
        "Price momentum bullish hai, isliye CE signal bana."
        if result["direction"] == "CE"
        else "Price momentum bearish hai, isliye PE signal bana."
    )

    flow_reason = (
        f"Option OI change {result['oi_change']:,.0f} aur "
        f"volume {result['volume']:,.0f} hai."
    )

    quality_reason = (
        f"Delta {result['delta']:.2f}, IV {result['iv']:.2f}, "
        f"score {result['probability_score']:.1f}% hai."
    )

    return [
        direction_reason,
        flow_reason,
        quality_reason,
    ]


def render_result(result, title):
    st.markdown(
        f'<div class="best-box">'
        f'<div class="main-title">{title}</div>',
        unsafe_allow_html=True,
    )

    row_one = st.columns(4)

    row_one[0].markdown(
        f'<div class="label">Stock</div>'
        f'<div class="value">{result["symbol_name"]}</div>',
        unsafe_allow_html=True,
    )

    row_one[1].markdown(
        f'<div class="label">Action</div>'
        f'<div class="value">BUY {result["direction"]}</div>',
        unsafe_allow_html=True,
    )

    row_one[2].markdown(
        f'<div class="label">Strike</div>'
        f'<div class="value">{result["strike"]:,.2f}</div>',
        unsafe_allow_html=True,
    )

    row_one[3].markdown(
        f'<div class="label">Expiry</div>'
        f'<div class="value">{result["expiry"]}</div>',
        unsafe_allow_html=True,
    )

    row_two = st.columns(5)

    row_two[0].markdown(
        f'<div class="label">Entry</div>'
        f'<div class="value">{money(result["entry"])}</div>',
        unsafe_allow_html=True,
    )

    row_two[1].markdown(
        f'<div class="label">Stop Loss</div>'
        f'<div class="value">{money(result["stop_loss"])}</div>',
        unsafe_allow_html=True,
    )

    row_two[2].markdown(
        f'<div class="label">Target 1</div>'
        f'<div class="value">{money(result["target_one"])}</div>',
        unsafe_allow_html=True,
    )

    row_two[3].markdown(
        f'<div class="label">Target 2</div>'
        f'<div class="value">{money(result["target_two"])}</div>',
        unsafe_allow_html=True,
    )

    row_two[4].markdown(
        f'<div class="label">Score</div>'
        f'<div class="value">{percentage(result["probability_score"])}</div>',
        unsafe_allow_html=True,
    )

    row_three = st.columns(4)

    row_three[0].markdown(
        f'<div class="label">Lot Size</div>'
        f'<div class="value">{result["lot_size"]:,.0f}</div>',
        unsafe_allow_html=True,
    )

    row_three[1].markdown(
        f'<div class="label">Total Paisa</div>'
        f'<div class="value">{money(result["total_cost"])}</div>',
        unsafe_allow_html=True,
    )

    row_three[2].markdown(
        f'<div class="label">Risk:Reward</div>'
        f'<div class="value">1:{result["risk_reward"]:.2f}</div>',
        unsafe_allow_html=True,
    )

    row_three[3].markdown(
        f'<div class="label">Formula</div>'
        f'<div class="value">FMFE</div>',
        unsafe_allow_html=True,
    )

    st.markdown("**Kyu chuna:**")

    for reason in reasons(result):
        st.write(f"- {reason}")

    st.markdown(
        "</div>",
        unsafe_allow_html=True,
    )


def option_chain_table(strikes, underlying_ltp):
    if not strikes:
        return pd.DataFrame()

    strike_values = sorted(strikes.keys())

    if underlying_ltp > 0:
        atm_index = min(
            range(len(strike_values)),
            key=lambda index: abs(
                strike_values[index] - underlying_ltp
            ),
        )

        start = max(0, atm_index - 7)
        end = min(len(strike_values), atm_index + 8)
        strike_values = strike_values[start:end]

    rows = []

    for strike in strike_values:
        data = strikes.get(strike, {})

        ce = option_leg(data, "CE")
        pe = option_leg(data, "PE")

        ce_oi = leg_number(ce, "oi", "open_interest")
        ce_previous_oi = leg_number(
            ce,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )

        pe_oi = leg_number(pe, "oi", "open_interest")
        pe_previous_oi = leg_number(
            pe,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )

        ce_iv = leg_number(ce, "iv", "implied_volatility")
        pe_iv = leg_number(pe, "iv", "implied_volatility")

        ce_delta = abs(greek(ce, "delta"))
        pe_delta = abs(greek(pe, "delta"))

        iv_values = [
            value for value in [ce_iv, pe_iv]
            if value > 0
        ]

        delta_values = [
            value for value in [ce_delta, pe_delta]
            if value > 0
        ]

        rows.append(
            {
                "Strike": strike,
                "CE LTP": leg_number(
                    ce,
                    "last_price",
                    "live_price",
                    "ltp",
                ),
                "CE OI Change": ce_oi - ce_previous_oi,
                "PE LTP": leg_number(
                    pe,
                    "last_price",
                    "live_price",
                    "ltp",
                ),
                "PE OI Change": pe_oi - pe_previous_oi,
                "IV": max(iv_values) if iv_values else 0.0,
                "Delta": (
                    sum(delta_values) / len(delta_values)
                    if delta_values
                    else 0.0
                ),
            }
        )

    return pd.DataFrame(rows)


# =========================================================
# LOGIN
# =========================================================

if not st.session_state.logged_in:
    st.markdown(
        '<div class="main-title">📈 IND F&O Option Scanner</div>',
        unsafe_allow_html=True,
    )

    st.subheader("IND API se login karo")

    token_input = st.text_input(
        "IND API Access Token dalo",
        type="password",
    )

    if st.button("Login", type="primary"):
        token_input = token_input.strip()

        if not token_input:
            st.error("Token dalo")
        else:
            with st.spinner("Token verify ho raha hai..."):
                response = api_get(
                    "/user/profile",
                    token_input,
                    timeout=25,
                    attempts=2,
                )

            if response is None:
                st.error("Token verify nahi ho paya")
            elif authorization_error(response):
                st.error("Token galat hai ya expire ho gaya")
            elif response.status_code != 200:
                st.error("Login verify nahi hua")
            else:
                st.session_state.token = token_input
                st.session_state.logged_in = True
                st.rerun()

    st.stop()


# =========================================================
# LOAD INSTRUMENTS
# =========================================================

token = st.session_state.token

try:
    if st.session_state.instruments is None:
        st.session_state.instruments = download_instruments(token)

    instruments = st.session_state.instruments

except PermissionError:
    expire_token()
    st.stop()

except Exception:
    st.error("Instrument data nahi mila, page refresh karke try karo")
    st.stop()

if st.session_state.universe is None:
    st.session_state.universe = build_fno_universe(instruments)

universe = st.session_state.universe
fno_df = instruments.get("fno", pd.DataFrame())

if universe.empty:
    st.error("F&O universe nahi bana. Equity aur F&O CSV mapping check karo")
    st.stop()


# =========================================================
# SIDEBAR
# =========================================================

with st.sidebar:
    st.header("Settings")

    capital = st.number_input(
        "Capital ₹",
        min_value=100.0,
        value=60000.0,
        step=1000.0,
    )

    auto_refresh = st.toggle(
        "Sirf Best Stock LTP refresh karo",
        value=False,
    )

    st.caption(
        f"F&O stocks mapped: {len(universe)}"
    )

    if st.button("Logout"):
        clear_login()
        st.rerun()


# =========================================================
# LTP AUTO REFRESH
# =========================================================

if auto_refresh and st.session_state.best_result:
    st_autorefresh(
        interval=15000,
        key="best_ltp_refresh",
    )

    current = st.session_state.best_result
    option_id = current.get("security_id", "")

    if option_id:
        try:
            option_quotes = fetch_cash_quotes(
                token,
                [option_id],
            )

            refreshed = option_quotes.get(
                str(option_id),
                {},
            )

            new_ltp = quote_value(
                refreshed,
                "live_price",
                "ltp",
                "last_price",
            )

            if new_ltp > 0:
                current["entry"] = new_ltp
                current["total_cost"] = (
                    new_ltp * current["lot_size"]
                )

                updated_levels = trade_levels(current)
                current.update(updated_levels)

                st.session_state.best_result = current

        except PermissionError:
            expire_token()
            st.stop()


# =========================================================
# FULL F&O SCAN
# =========================================================

st.markdown(
    '<div class="main-title">F&O Best Option Search</div>',
    unsafe_allow_html=True,
)

st.caption(
    "Pehle poore mapped F&O universe ke cash quotes scan honge, "
    "phir strong candidates ki option chain check hogi."
)

if st.button(
    "Best Stock Find Karo",
    type="primary",
    use_container_width=True,
):
    st.session_state.best_result = None
    st.session_state.best_chain = None
    st.session_state.top_results = []
    st.session_state.scan_message = ""

    total = len(universe)
    progress = st.progress(0)
    status = st.empty()

    try:
        all_ids = universe["security_id"].astype(str).tolist()

        status.info(
            f"Poore F&O universe ka quote scan ho raha hai: 0/{total}"
        )

        quotes = {}

        # 100 stocks ke batches:
        # 200+ stocks complete scan hoga aur ek bad batch se app crash nahi karega.
        for start in range(0, total, 100):
            batch_ids = all_ids[start:start + 100]

            batch_quotes = fetch_cash_quotes(
                token,
                batch_ids,
            )

            quotes.update(batch_quotes)

            done = min(
                start + len(batch_ids),
                total,
            )

            progress.progress(done / total)
            status.info(
                f"Poore F&O stocks scan ho rahe hain: {done}/{total}"
            )

        candidates = []

        for _, row in universe.iterrows():
            security_id = str(row["security_id"])
            quote = quotes.get(security_id, {})

            if not quote:
                continue

            signal = underlying_signal(quote)

            if signal is None:
                continue

            candidates.append(
                {
                    "symbol_name": row["symbol_name"],
                    "security_id": security_id,
                    "quote": quote,
                    "strength": signal["strength"],
                    "base_score": signal["base_score"],
                }
            )

        candidates.sort(
            key=lambda item: (
                item["strength"],
                item["base_score"],
            ),
            reverse=True,
        )

        if not candidates:
            progress.empty()
            status.empty()
            st.session_state.scan_message = (
                "Live quote data nahi mila"
            )
        else:
            # Quotes poore universe ke check hue.
            # Option-chain calls top 35 candidates par rakhe gaye
            # taaki rate limit aur unnecessary API load avoid ho.
            shortlist = candidates[:35]
            analyzed = []

            for index, candidate in enumerate(shortlist, 1):
                status.info(
                    f"Option chain check ho rahi hai: "
                    f"{index}/{len(shortlist)} - "
                    f"{candidate['symbol_name']}"
                )

                try:
                    result, chain, error = analyze_stock(
                        token=token,
                        symbol_name=candidate["symbol_name"],
                        security_id=candidate["security_id"],
                        quote=candidate["quote"],
                        fno_df=fno_df,
                        capital=capital,
                    )

                    if result is not None:
                        analyzed.append(
                            {
                                "result": result,
                                "chain": chain,
                            }
                        )

                except PermissionError:
                    raise

                except Exception:
                    continue

            analyzed.sort(
                key=lambda item: item["result"]["probability_score"],
                reverse=True,
            )

            progress.empty()
            status.empty()

            if not analyzed:
                st.session_state.scan_message = (
                    "Abhi koi strong option signal nahi mila, wait karo"
                )
            else:
                best = analyzed[0]

                st.session_state.best_result = best["result"]
                st.session_state.best_chain = best["chain"]
                st.session_state.top_results = [
                    item["result"]
                    for item in analyzed[:5]
                ]
                st.session_state.last_scan = (
                    now_ist().strftime("%Y-%m-%d %H:%M:%S")
                )

    except PermissionError:
        progress.empty()
        status.empty()
        expire_token()
        st.stop()

    except Exception:
        progress.empty()
        status.empty()
        st.error(
            "Scan ke dauran error aaya. Dobara Best Stock Find Karo."
        )


if st.session_state.scan_message:
    st.warning(st.session_state.scan_message)


# =========================================================
# BEST RESULT
# =========================================================

if st.session_state.best_result:
    best = st.session_state.best_result

    render_result(
        best,
        "1 BEST STOCK - LIVE FORMULA RESULT",
    )

    st.subheader("Top 5 stocks")

    top_table = pd.DataFrame(
        [
            result_row(result)
            for result in st.session_state.top_results
        ]
    )

    if not top_table.empty:
        st.dataframe(
            top_table,
            use_container_width=True,
            hide_index=True,
        )

    st.subheader(
        f"{best['symbol_name']} option chain"
    )

    chain_table = option_chain_table(
        st.session_state.best_chain,
        best["underlying_ltp"],
    )

    if chain_table.empty:
        st.warning("Option chain data nahi mila")
    else:
        st.dataframe(
            chain_table,
            use_container_width=True,
            hide_index=True,
        )

    st.caption(
        f"Last full scan: {st.session_state.last_scan} IST"
    )


# =========================================================
# IMPROVED INDIVIDUAL STOCK SEARCH
# =========================================================

st.divider()
st.subheader("Kisi bhi F&O stock ka signal dekho")

search_name = st.text_input(
    "Stock ka naam ya symbol dalo",
    placeholder="SWIGGY, RELIANCE, TCS, INFY",
)

if st.button(
    "Is stock ka signal nikalo",
    key="individual_search",
):
    selected = find_stock(
        universe,
        search_name,
    )

    if selected is None:
        st.error(
            "Ye stock F&O universe me nahi mila. "
            "Sirf current NSE F&O stock symbol dalo."
        )
    else:
        symbol_name = str(selected["symbol_name"])
        security_id = str(selected["security_id"])

        try:
            quotes = fetch_cash_quotes(
                token,
                [security_id],
            )

            quote = quotes.get(security_id, {})

            if not quote:
                st.error(
                    f"{symbol_name} ka live quote available nahi hai"
                )
            else:
                with st.spinner(
                    f"{symbol_name} ka option chain check ho raha hai..."
                ):
                    result, chain, error = analyze_stock(
                        token=token,
                        symbol_name=symbol_name,
                        security_id=security_id,
                        quote=quote,
                        fno_df=fno_df,
                        capital=capital,
                    )

                if result is None:
                    st.warning(
                        f"{symbol_name} me abhi strong option signal nahi hai"
                    )

                    if error:
                        st.caption(error)
                else:
                    st.session_state.search_result = result
                    st.session_state.search_chain = chain

        except PermissionError:
            expire_token()
            st.stop()

        except Exception:
            st.error(
                f"{symbol_name} ka data read nahi ho paya"
            )


if st.session_state.search_result:
    searched = st.session_state.search_result

    render_result(
        searched,
        "SEARCHED STOCK SIGNAL",
    )

    searched_chain = option_chain_table(
        st.session_state.search_chain,
        searched["underlying_ltp"],
    )

    if not searched_chain.empty:
        st.subheader(
            f"{searched['symbol_name']} ka option chain"
        )

        st.dataframe(
            searched_chain,
            use_container_width=True,
            hide_index=True,
        )
