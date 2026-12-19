import io
import math
import re
import time
from datetime import datetime, date
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh


# ---------------------------------------------------------
# App setup
# ---------------------------------------------------------

st.set_page_config(
    page_title="TFOE Option Finder",
    page_icon="📈",
    layout="wide",
)

BASE_URL = "https://api.indstocks.com"
IST = ZoneInfo("Asia/Kolkata")

st.markdown(
    """
    <style>
    .big-title {
        font-size: 32px;
        font-weight: 800;
        color: #0f766e;
        margin-bottom: 8px;
    }
    .best-card {
        border: 2px solid #0f766e;
        border-radius: 14px;
        padding: 18px;
        background-color: #f0fdfa;
        margin-bottom: 18px;
    }
    .metric-label {
        color: #475569;
        font-size: 13px;
    }
    .metric-value {
        font-size: 21px;
        font-weight: 700;
        color: #0f172a;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------
# Session state
# ---------------------------------------------------------

DEFAULT_STATE = {
    "token": "",
    "logged_in": False,
    "scan_result": None,
    "scan_table": None,
    "scan_message": "",
    "selected_chain": None,
    "selected_stock": None,
    "last_scan_time": None,
    "search_result": None,
}

for key, value in DEFAULT_STATE.items():
    if key not in st.session_state:
        st.session_state[key] = value


# ---------------------------------------------------------
# Common helpers
# ---------------------------------------------------------

def now_ist():
    return datetime.now(IST)


def normalize_text(value):
    if value is None:
        return ""
    text = str(value).upper().strip()
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_number(value, default=0.0):
    try:
        if value is None:
            return default
        if isinstance(value, str):
            value = value.replace(",", "").strip()
            if value == "":
                return default
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return default
        return number
    except Exception:
        return default


def format_price(value):
    number = clean_number(value)
    return f"₹{number:,.2f}"


def format_percent(value):
    return f"{clean_number(value):.2f}%"


def format_date(value):
    if value is None or str(value).strip() == "":
        return ""
    parsed = pd.to_datetime(value, errors="coerce", dayfirst=False)
    if pd.isna(parsed):
        parsed = pd.to_datetime(value, errors="coerce", dayfirst=True)
    if pd.isna(parsed):
        return str(value)
    return parsed.strftime("%Y-%m-%d")


def safe_json(response):
    try:
        return response.json()
    except Exception:
        return {}


def auth_failed(response):
    return response.status_code in (401, 403) or (
        response.status_code == 400
        and "author" in response.text.lower()
    )


def expire_login():
    st.session_state.token = ""
    st.session_state.logged_in = False
    st.session_state.scan_result = None
    st.session_state.scan_table = None
    st.session_state.selected_chain = None
    st.session_state.selected_stock = None
    st.session_state.search_result = None


def show_expiry_message():
    st.error("Token expire ho gaya, naya token dalo")


def api_get(path, token, params=None, timeout=30, retries=3):
    """
    API request helper:
    - Authorization header me token direct bhejta hai.
    - 429 par chhota wait karke retry karta hai.
    - Ek bad request ki wajah se app crash nahi hota.
    """
    headers = {"Authorization": token}
    url = f"{BASE_URL}{path}"

    last_response = None

    for attempt in range(retries):
        try:
            response = requests.get(
                url,
                headers=headers,
                params=params,
                timeout=timeout,
            )
            last_response = response

            if auth_failed(response):
                return response

            if response.status_code == 429:
                time.sleep(1.2 + attempt * 1.3)
                continue

            return response

        except requests.RequestException:
            if attempt < retries - 1:
                time.sleep(0.8 + attempt * 0.8)
            else:
                return None

    return last_response


# ---------------------------------------------------------
# Instrument loading
# ---------------------------------------------------------

@st.cache_data(ttl=3600, show_spinner=False)
def load_instruments_cached(token):
    sources = ["equity", "fno", "index"]
    result = {}

    for source in sources:
        response = api_get(
            "/market/instruments",
            token,
            params={"source": source},
            timeout=60,
            retries=3,
        )

        if response is None:
            raise RuntimeError(f"{source} data nahi mila")

        if auth_failed(response):
            raise PermissionError("AUTH_ERROR")

        if response.status_code != 200:
            raise RuntimeError(f"{source} instruments load nahi hue")

        try:
            dataframe = pd.read_csv(io.StringIO(response.text))
        except Exception as exc:
            raise RuntimeError(f"{source} CSV read nahi hua: {exc}")

        dataframe.columns = [
            str(column).strip().upper()
            for column in dataframe.columns
        ]

        result[source] = dataframe

    return result


def find_column(dataframe, names):
    for name in names:
        if name in dataframe.columns:
            return name
    return None


def build_equity_mapping(equity_df):
    """
    Full name aur short trading symbol dono se mapping banayi jaati hai,
    taaki SYMBOL_NAME mismatch ki wajah se universe zero na ho.
    """
    mapping = {}

    symbol_col = find_column(equity_df, ["SYMBOL_NAME", "SYMBOL", "SECURITY_NAME"])
    trading_col = find_column(
        equity_df,
        ["TRADING_SYMBOL", "SYMBOL", "SHORT_NAME"],
    )
    security_col = find_column(equity_df, ["SECURITY_ID", "SECURITYID"])
    exch_col = find_column(equity_df, ["EXCH", "EXCHANGE"])

    if symbol_col is None or security_col is None:
        return mapping

    for _, row in equity_df.iterrows():
        exchange = str(row.get(exch_col, "NSE")).upper() if exch_col else "NSE"
        if exchange != "NSE":
            continue

        security_id = str(row.get(security_col, "")).strip()
        if not security_id or security_id.lower() == "nan":
            continue

        names = []

        if symbol_col:
            names.append(row.get(symbol_col, ""))

        if trading_col:
            names.append(row.get(trading_col, ""))

        for name in names:
            normalized = normalize_text(name)
            if normalized:
                mapping[normalized] = security_id

    return mapping


def resolve_equity_security_id(name, equity_mapping):
    normalized = normalize_text(name)

    if normalized in equity_mapping:
        return equity_mapping[normalized]

    compact = normalized.replace(" ", "")

    for key, security_id in equity_mapping.items():
        key_compact = key.replace(" ", "")
        if compact == key_compact:
            return security_id
        if compact in key_compact or key_compact in compact:
            return security_id

    return None


def prepare_universe(instruments):
    equity_df = instruments.get("equity", pd.DataFrame())
    fno_df = instruments.get("fno", pd.DataFrame())

    if equity_df.empty or fno_df.empty:
        return pd.DataFrame()

    equity_mapping = build_equity_mapping(equity_df)

    fno_symbol_col = find_column(
        fno_df,
        ["SYMBOL_NAME", "UNDERLYING_SYMBOL", "SYMBOL"],
    )

    if fno_symbol_col is None:
        return pd.DataFrame()

    rows = []

    for symbol_name in fno_df[fno_symbol_col].dropna().unique():
        symbol_name = str(symbol_name).strip()
        if not symbol_name:
            continue

        security_id = resolve_equity_security_id(
            symbol_name,
            equity_mapping,
        )

        if not security_id:
            continue

        rows.append(
            {
                "symbol_name": symbol_name,
                "security_id": security_id,
            }
        )

    universe = pd.DataFrame(rows).drop_duplicates(
        subset=["security_id"]
    )

    return universe.reset_index(drop=True)


def get_symbol_fno_rows(fno_df, symbol_name):
    symbol_col = find_column(
        fno_df,
        ["SYMBOL_NAME", "UNDERLYING_SYMBOL", "SYMBOL"],
    )

    if symbol_col is None:
        return pd.DataFrame()

    target = normalize_text(symbol_name)

    mask = fno_df[symbol_col].astype(str).map(
        lambda value: normalize_text(value) == target
    )

    return fno_df.loc[mask].copy()


def get_nearest_expiry(fno_df, symbol_name):
    rows = get_symbol_fno_rows(fno_df, symbol_name)

    if rows.empty:
        return None

    expiry_col = find_column(rows, ["EXPIRY_DATE", "EXPIRY"])
    if expiry_col is None:
        return None

    today = now_ist().date()
    valid_dates = []

    for value in rows[expiry_col].dropna().unique():
        parsed = pd.to_datetime(
            str(value),
            errors="coerce",
            dayfirst=False,
        )

        if pd.isna(parsed):
            parsed = pd.to_datetime(
                str(value),
                errors="coerce",
                dayfirst=True,
            )

        if pd.isna(parsed):
            continue

        expiry_date = parsed.date()

        if expiry_date >= today:
            valid_dates.append(expiry_date)

    if not valid_dates:
        return None

    return min(valid_dates).strftime("%Y-%m-%d")


# ---------------------------------------------------------
# Quotes
# ---------------------------------------------------------

def extract_quote_map(payload):
    if not isinstance(payload, dict):
        return {}

    data = payload.get("data", {})
    if isinstance(data, dict):
        return data

    if isinstance(data, list):
        result = {}
        for item in data:
            if not isinstance(item, dict):
                continue

            key = (
                item.get("scrip_code")
                or item.get("scrip_code")
                or item.get("security_id")
                or item.get("SECURITY_ID")
            )

            if key is not None:
                result[str(key)] = item

        return result

    return {}


def fetch_quotes(token, security_ids):
    security_ids = [
        str(value).strip()
        for value in security_ids
        if str(value).strip()
    ]

    if not security_ids:
        return {}

    scrip_codes = ",".join(
        f"NSE_{security_id}"
        for security_id in security_ids
    )

    response = api_get(
        "/market/quotes/full",
        token,
        params={"scrip-codes": scrip_codes},
        timeout=30,
        retries=3,
    )

    if response is None:
        return {}

    if auth_failed(response):
        raise PermissionError("AUTH_ERROR")

    if response.status_code != 200:
        return {}

    payload = safe_json(response)
    raw_quotes = extract_quote_map(payload)
    normalized = {}

    for key, quote in raw_quotes.items():
        if not isinstance(quote, dict):
            continue

        clean_key = str(key).replace("NSE_", "").strip()
        normalized[clean_key] = quote

    return normalized


def quote_value(quote, *keys):
    for key in keys:
        if key in quote and quote.get(key) is not None:
            return clean_number(quote.get(key))
    return 0.0


# ---------------------------------------------------------
# TFOE formula
# ---------------------------------------------------------

def calculate_underlying_signal(quote):
    live_price = quote_value(quote, "live_price", "ltp", "last_price")
    day_change = quote_value(
        quote,
        "day_change_percentage",
        "change_percentage",
        "percent_change",
    )
    volume = quote_value(quote, "volume")
    open_price = quote_value(quote, "open")
    high_price = quote_value(quote, "high")
    low_price = quote_value(quote, "low")
    prev_close = quote_value(quote, "prev_close", "previous_close")

    trend_component = max(-1.0, min(1.0, day_change / 2.0))

    if prev_close > 0 and live_price > 0:
        gap_component = max(
            -1.0,
            min(1.0, ((live_price - prev_close) / prev_close) * 20),
        )
    else:
        gap_component = 0.0

    if high_price > low_price and live_price > 0:
        range_component = (
            ((live_price - low_price) / (high_price - low_price)) * 2
        ) - 1
        range_component = max(-1.0, min(1.0, range_component))
    else:
        range_component = 0.0

    if open_price > 0 and live_price > 0:
        open_component = max(
            -1.0,
            min(1.0, ((live_price - open_price) / open_price) * 20),
        )
    else:
        open_component = 0.0

    volume_component = 0.0
    if volume > 0:
        volume_component = min(1.0, math.log10(volume + 1) / 7.0)

    signed_score = (
        0.38 * trend_component
        + 0.22 * gap_component
        + 0.25 * range_component
        + 0.15 * open_component
    )

    direction = "CE" if signed_score >= 0 else "PE"

    strength = abs(signed_score)
    base_score = 50 + strength * 38 + volume_component * 12
    base_score = max(0.0, min(100.0, base_score))

    return {
        "direction": direction,
        "signed_score": signed_score,
        "strength": strength,
        "base_score": base_score,
        "volume_component": volume_component,
        "live_price": live_price,
        "day_change": day_change,
    }


def get_leg(strike_data, option_type):
    if not isinstance(strike_data, dict):
        return {}

    candidates = [
        option_type.lower(),
        option_type.upper(),
        "call" if option_type == "CE" else "put",
        "CALL" if option_type == "CE" else "PUT",
    ]

    for key in candidates:
        value = strike_data.get(key)
        if isinstance(value, dict):
            return value

    return {}


def leg_value(leg, *keys):
    for key in keys:
        if key in leg and leg.get(key) is not None:
            return clean_number(leg.get(key))
    return 0.0


def get_greek(leg, greek_name):
    greeks = leg.get("greeks", {})
    if not isinstance(greeks, dict):
        return 0.0
    return clean_number(greeks.get(greek_name))


def parse_option_chain(payload):
    if not isinstance(payload, dict):
        return None, {}

    data = payload.get("data", {})
    if not isinstance(data, dict):
        return None, {}

    underlying_ltp = clean_number(
        data.get("underlying_ltp")
        or data.get("underlyingLtp")
        or data.get("ltp")
    )

    strikes = data.get("strikes", {})
    if not isinstance(strikes, dict):
        return underlying_ltp, {}

    parsed = {}

    for strike_key, strike_data in strikes.items():
        try:
            strike = float(strike_key)
        except Exception:
            continue

        if not isinstance(strike_data, dict):
            continue

        parsed[strike] = strike_data

    return underlying_ltp, dict(sorted(parsed.items()))


def fetch_option_chain(
    token,
    security_id,
    expiry,
    strike_count=10,
):
    response = api_get(
        "/market/option-chain",
        token,
        params={
            "exchange": "NSE",
            "segment": "EQUITY",
            "underlying-scrip": str(security_id),
            "expiry": expiry,
            "strike_count": str(strike_count),
        },
        timeout=30,
        retries=3,
    )

    if response is None:
        return None, {}, "Option chain data nahi mila"

    if auth_failed(response):
        raise PermissionError("AUTH_ERROR")

    if response.status_code == 429:
        return None, {}, "Rate limit aa gaya, thodi der baad try karo"

    if response.status_code != 200:
        return None, {}, "Option chain available nahi hai"

    underlying_ltp, strikes = parse_option_chain(
        safe_json(response)
    )

    if not strikes:
        return None, {}, "Option chain empty hai"

    return underlying_ltp, strikes, ""


def select_option_from_chain(
    strikes,
    direction,
    underlying_ltp,
    capital,
    lot_size,
    base_score,
):
    if not strikes:
        return None

    strike_values = sorted(strikes.keys())

    if underlying_ltp <= 0:
        atm_strike = strike_values[len(strike_values) // 2]
    else:
        atm_strike = min(
            strike_values,
            key=lambda strike: abs(strike - underlying_ltp),
        )

    nearby_strikes = sorted(
        strike_values,
        key=lambda strike: abs(strike - atm_strike)
    )[:7]

    best = None

    for strike in nearby_strikes:
        strike_data = strikes.get(strike, {})
        leg = get_leg(strike_data, direction)

        if not leg:
            continue

        premium = leg_value(
            leg,
            "last_price",
            "live_price",
            "ltp",
        )

        if premium <= 0:
            continue

        lot_size_clean = max(1.0, clean_number(lot_size, 1.0))
        total_cost = premium * lot_size_clean

        if total_cost > capital:
            continue

        oi = leg_value(leg, "oi", "open_interest")
        previous_oi = leg_value(
            leg,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )
        oi_change = oi - previous_oi

        volume = leg_value(leg, "volume")
        iv = leg_value(leg, "iv", "implied_volatility")
        delta = abs(get_greek(leg, "delta"))
        gamma = abs(get_greek(leg, "gamma"))

        bid = leg_value(
            leg,
            "top_bid_price",
            "best_bid_price",
            "bid_price",
        )
        ask = leg_value(
            leg,
            "top_ask_price",
            "best_ask_price",
            "ask_price",
        )

        if bid > 0 and ask > 0 and ask >= bid:
            spread_ratio = (ask - bid) / ask
        else:
            spread_ratio = 0.20

        strike_distance = (
            abs(strike - atm_strike) / max(abs(atm_strike), 1)
        )

        delta_quality = max(
            0.0,
            1.0 - abs(delta - 0.48) / 0.48,
        )

        flow_quality = 0.0
        if oi_change > 0:
            flow_quality += 0.35
        if volume > 0:
            flow_quality += min(0.30, math.log10(volume + 1) / 8)
        if oi > 0:
            flow_quality += min(0.20, math.log10(oi + 1) / 10)

        iv_penalty = min(0.25, max(0.0, iv - 35) / 100)
        spread_penalty = min(0.25, spread_ratio)

        option_quality = (
            0.36 * delta_quality
            + 0.34 * flow_quality
            + 0.18 * max(0.0, 1.0 - strike_distance * 20)
            + 0.12 * max(0.0, 1.0 - spread_penalty * 4)
            - iv_penalty
            - spread_penalty
        )

        combined_score = (
            0.62 * base_score
            + 38 * option_quality
        )

        if delta < 0.20 or delta > 0.80:
            combined_score -= 8

        if spread_ratio > 0.12:
            combined_score -= 8

        if combined_score < 0:
            combined_score = 0

        candidate = {
            "strike": strike,
            "direction": direction,
            "premium": premium,
            "lot_size": lot_size_clean,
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
            "score": combined_score,
        }

        if best is None or candidate["score"] > best["score"]:
            best = candidate

    return best


def calculate_trade_levels(option_data, underlying_signal):
    entry = clean_number(option_data["premium"])
    iv = clean_number(option_data.get("iv"))
    score = clean_number(option_data.get("score"))

    iv_factor = min(0.12, max(0.0, iv / 1000))
    conviction_factor = max(
        0.0,
        min(0.08, (score - 60) / 500),
    )

    risk_percent = 0.14 + iv_factor - conviction_factor
    risk_percent = max(0.10, min(0.24, risk_percent))

    stop_loss = entry * (1 - risk_percent)

    target_one_multiple = 1.25 + max(
        0.0,
        min(0.50, (score - 60) / 80),
    )

    target_two_multiple = target_one_multiple + 0.85

    risk_amount = entry - stop_loss
    target_one = entry + risk_amount * target_one_multiple
    target_two = entry + risk_amount * target_two_multiple

    risk_reward = (
        (target_one - entry) / risk_amount
        if risk_amount > 0
        else 0
    )

    return {
        "entry": entry,
        "stop_loss": stop_loss,
        "target_one": target_one,
        "target_two": target_two,
        "risk_reward": risk_reward,
        "risk_percent": risk_percent * 100,
    }


# ---------------------------------------------------------
# Candidate analysis
# ---------------------------------------------------------

def get_lot_size(fno_df, symbol_name, direction, strike, expiry):
    rows = get_symbol_fno_rows(fno_df, symbol_name)

    if rows.empty:
        return 1.0

    option_col = find_column(rows, ["OPTION_TYPE", "OPTION"])
    strike_col = find_column(rows, ["STRIKE_PRICE", "STRIKE"])
    expiry_col = find_column(rows, ["EXPIRY_DATE", "EXPIRY"])
    lot_col = find_column(rows, ["LOT_UNITS", "LOT_SIZE"])

    if lot_col is None:
        return 1.0

    filtered = rows.copy()

    if option_col:
        filtered = filtered[
            filtered[option_col].astype(str).str.upper().eq(direction)
        ]

    if strike_col:
        filtered["_strike_num"] = pd.to_numeric(
            filtered[strike_col],
            errors="coerce",
        )
        filtered = filtered[
            (filtered["_strike_num"] - float(strike)).abs() < 0.01
        ]

    if expiry_col:
        filtered["_expiry_date"] = pd.to_datetime(
            filtered[expiry_col],
            errors="coerce",
            dayfirst=False,
        )
        target_expiry = pd.to_datetime(expiry, errors="coerce")
        if not pd.isna(target_expiry):
            same_expiry = filtered[
                filtered["_expiry_date"].dt.date == target_expiry.date()
            ]
            if not same_expiry.empty:
                filtered = same_expiry

    if filtered.empty:
        return 1.0

    return max(
        1.0,
        clean_number(filtered.iloc[0].get(lot_col), 1.0),
    )


def analyze_stock(
    token,
    symbol_name,
    security_id,
    quote,
    fno_df,
    capital,
):
    underlying_signal = calculate_underlying_signal(quote)

    if underlying_signal["strength"] < 0.10:
        return None, None, "Trend weak hai"

    expiry = get_nearest_expiry(fno_df, symbol_name)

    if not expiry:
        return None, None, "Nearest expiry nahi mili"

    underlying_ltp, strikes, chain_error = fetch_option_chain(
        token,
        security_id,
        expiry,
        strike_count=10,
    )

    if chain_error:
        return None, None, chain_error

    if underlying_ltp <= 0:
        underlying_ltp = underlying_signal["live_price"]

    rough_lot_size = 1.0
    selected_option = select_option_from_chain(
        strikes=strikes,
        direction=underlying_signal["direction"],
        underlying_ltp=underlying_ltp,
        capital=capital,
        lot_size=rough_lot_size,
        base_score=underlying_signal["base_score"],
    )

    if selected_option is None:
        return None, None, "Capital ke andar suitable option nahi mila"

    correct_lot_size = get_lot_size(
        fno_df=fno_df,
        symbol_name=symbol_name,
        direction=selected_option["direction"],
        strike=selected_option["strike"],
        expiry=expiry,
    )

    if selected_option["premium"] * correct_lot_size > capital:
        return None, None, "Option premium capital se zyada hai"

    selected_option["lot_size"] = correct_lot_size
    selected_option["total_cost"] = (
        selected_option["premium"] * correct_lot_size
    )

    trade_levels = calculate_trade_levels(
        selected_option,
        underlying_signal,
    )

    final_score = (
        0.72 * selected_option["score"]
        + 0.28 * underlying_signal["base_score"]
    )
    final_score = max(0.0, min(100.0, final_score))

    if final_score < 62:
        return None, None, "Signal strong nahi hai"

    selected_option.update(trade_levels)
    selected_option["probability_score"] = final_score
    selected_option["symbol_name"] = symbol_name
    selected_option["underlying_security_id"] = str(security_id)
    selected_option["expiry"] = expiry
    selected_option["underlying_ltp"] = underlying_ltp
    selected_option["underlying_day_change"] = (
        underlying_signal["day_change"]
    )
    selected_option["underlying_strength"] = (
        underlying_signal["strength"]
    )

    return selected_option, strikes, ""


def make_reason_lines(result):
    direction_text = (
        "Stock ka momentum bullish hai, isliye CE choose hua."
        if result["direction"] == "CE"
        else "Stock ka momentum bearish hai, isliye PE choose hua."
    )

    flow_text = (
        f"Option flow positive hai: OI change {result['oi_change']:,.0f}, "
        f"volume {result['volume']:,.0f}."
    )

    quality_text = (
        f"Delta {result['delta']:.2f}, IV {result['iv']:.2f} aur "
        f"formula score {result['probability_score']:.1f}% hai."
    )

    return [
        direction_text,
        flow_text,
        quality_text,
    ]


# ---------------------------------------------------------
# Tables and display
# ---------------------------------------------------------

def build_chain_table(strikes, underlying_ltp):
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
        start = max(0, atm_index - 5)
        end = min(len(strike_values), atm_index + 6)
        strike_values = strike_values[start:end]

    rows = []

    for strike in strike_values:
        data = strikes.get(strike, {})
        ce = get_leg(data, "CE")
        pe = get_leg(data, "PE")

        ce_oi = leg_value(ce, "oi", "open_interest")
        ce_prev_oi = leg_value(
            ce,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )

        pe_oi = leg_value(pe, "oi", "open_interest")
        pe_prev_oi = leg_value(
            pe,
            "previous_oi",
            "prev_oi",
            "previous_open_interest",
        )

        ce_iv = leg_value(ce, "iv", "implied_volatility")
        pe_iv = leg_value(pe, "iv", "implied_volatility")
        ce_delta = get_greek(ce, "delta")
        pe_delta = get_greek(pe, "delta")

        iv_values = [value for value in [ce_iv, pe_iv] if value > 0]
        delta_values = [
            value for value in [abs(ce_delta), abs(pe_delta)]
            if value > 0
        ]

        rows.append(
            {
                "Strike": strike,
                "CE LTP": leg_value(
                    ce,
                    "last_price",
                    "live_price",
                    "ltp",
                ),
                "CE OI Change": ce_oi - ce_prev_oi,
                "PE LTP": leg_value(
                    pe,
                    "last_price",
                    "live_price",
                    "ltp",
                ),
                "PE OI Change": pe_oi - pe_prev_oi,
                "IV": max(iv_values) if iv_values else 0.0,
                "Delta": (
                    sum(delta_values) / len(delta_values)
                    if delta_values
                    else 0.0
                ),
            }
        )

    return pd.DataFrame(rows)


def result_to_table_row(result):
    return {
        "Stock": result["symbol_name"],
        "CE/PE": result["direction"],
        "Strike": result["strike"],
        "Expiry": result["expiry"],
        "Entry": format_price(result["entry"]),
        "Stop Loss": format_price(result["stop_loss"]),
        "Target 1": format_price(result["target_one"]),
        "Target 2": format_price(result["target_two"]),
        "Lot Size": int(result["lot_size"])
        if float(result["lot_size"]).is_integer()
        else result["lot_size"],
        "Total Paisa": format_price(result["total_cost"]),
        "Risk:Reward": f"1:{result['risk_reward']:.2f}",
        "Score": f"{result['probability_score']:.1f}%",
    }


def render_result_card(result, heading="1 BEST STOCK"):
    reasons = make_reason_lines(result)

    st.markdown(
        f'<div class="big-title">{heading}</div>',
        unsafe_allow_html=True,
    )

    st.markdown(
        '<div class="best-card">',
        unsafe_allow_html=True,
    )

    first_row = st.columns(4)
    first_row[0].markdown(
        f'<div class="metric-label">Stock</div>'
        f'<div class="metric-value">{result["symbol_name"]}</div>',
        unsafe_allow_html=True,
    )
    first_row[1].markdown(
        f'<div class="metric-label">Direction</div>'
        f'<div class="metric-value">{result["direction"]}</div>',
        unsafe_allow_html=True,
    )
    first_row[2].markdown(
        f'<div class="metric-label">Strike Price</div>'
        f'<div class="metric-value">{result["strike"]:,.2f}</div>',
        unsafe_allow_html=True,
    )
    first_row[3].markdown(
        f'<div class="metric-label">Expiry</div>'
        f'<div class="metric-value">{result["expiry"]}</div>',
        unsafe_allow_html=True,
    )

    second_row = st.columns(5)
    second_row[0].markdown(
        f'<div class="metric-label">Entry Price</div>'
        f'<div class="metric-value">{format_price(result["entry"])}</div>',
        unsafe_allow_html=True,
    )
    second_row[1].markdown(
        f'<div class="metric-label">Stop Loss</div>'
        f'<div class="metric-value">{format_price(result["stop_loss"])}</div>',
        unsafe_allow_html=True,
    )
    second_row[2].markdown(
        f'<div class="metric-label">Target 1</div>'
        f'<div class="metric-value">{format_price(result["target_one"])}</div>',
        unsafe_allow_html=True,
    )
    second_row[3].markdown(
        f'<div class="metric-label">Target 2</div>'
        f'<div class="metric-value">{format_price(result["target_two"])}</div>',
        unsafe_allow_html=True,
    )
    second_row[4].markdown(
        f'<div class="metric-label">Score</div>'
        f'<div class="metric-value">{result["probability_score"]:.1f}%</div>',
        unsafe_allow_html=True,
    )

    third_row = st.columns(4)
    third_row[0].markdown(
        f'<div class="metric-label">Lot Size</div>'
        f'<div class="metric-value">{result["lot_size"]:,.0f}</div>',
        unsafe_allow_html=True,
    )
    third_row[1].markdown(
        f'<div class="metric-label">Total Paisa</div>'
        f'<div class="metric-value">{format_price(result["total_cost"])}</div>',
        unsafe_allow_html=True,
    )
    third_row[2].markdown(
        f'<div class="metric-label">Risk:Reward</div>'
        f'<div class="metric-value">1:{result["risk_reward"]:.2f}</div>',
        unsafe_allow_html=True,
    )
    third_row[3].markdown(
        f'<div class="metric-label">Formula</div>'
        f'<div class="metric-value">TFOE</div>',
        unsafe_allow_html=True,
    )

    st.markdown("**Kyu chuna:**")
    for reason in reasons:
        st.write(f"- {reason}")

    st.markdown(
        '</div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------
# Login screen
# ---------------------------------------------------------

if not st.session_state.logged_in:
    st.title("📈 TFOE Option Finder")
    st.subheader("IND API se login karo")

    token_input = st.text_input(
        "IND API Access Token dalo",
        type="password",
        key="token_input",
    )

    if st.button("Login", type="primary"):
        token_input = token_input.strip()

        if not token_input:
            st.error("Token dalo")
        else:
            with st.spinner("Token verify ho raha hai..."):
                profile_response = api_get(
                    "/user/profile",
                    token_input,
                    timeout=20,
                    retries=2,
                )

            if profile_response is None:
                st.error("Login verify nahi ho paya")
            elif auth_failed(profile_response):
                st.error("Token galat hai ya expire ho gaya")
            elif profile_response.status_code != 200:
                st.error("Token verify nahi hua")
            else:
                st.session_state.token = token_input
                st.session_state.logged_in = True
                st.success("Login ho gaya")
                st.rerun()

    st.stop()


# ---------------------------------------------------------
# Logged-in app
# ---------------------------------------------------------

token = st.session_state.token

st.title("📈 TFOE Option Finder")
st.caption(
    "Real IND API data ke basis par intraday option buying signal."
)

with st.sidebar:
    st.header("Settings")

    capital = st.number_input(
        "Capital ₹",
        min_value=100.0,
        value=5000.0,
        step=500.0,
    )

    auto_refresh = st.toggle(
        "Auto-refresh LTP",
        value=False,
    )

    if st.button("Logout"):
        expire_login()
        st.rerun()


try:
    instruments = load_instruments_cached(token)
except PermissionError:
    show_expiry_message()
    if st.button("Naya token dalo"):
        expire_login()
        st.rerun()
    st.stop()
except Exception:
    st.error("Instrument data nahi mila, thodi der baad try karo")
    st.stop()

equity_df = instruments.get("equity", pd.DataFrame())
fno_df = instruments.get("fno", pd.DataFrame())

universe = prepare_universe(instruments)

if universe.empty:
    st.error("F&O stock universe nahi mila")
    st.stop()


# ---------------------------------------------------------
# Auto-refresh: only selected best option LTP
# ---------------------------------------------------------

if auto_refresh and st.session_state.scan_result is not None:
    st_autorefresh(
        interval=15000,
        key="tfoe_ltp_refresh",
    )

    current_result = st.session_state.scan_result
    option_security_id = current_result.get("security_id", "")

    if option_security_id:
        try:
            option_quote_map = fetch_quotes(
                token,
                [option_security_id],
            )
            refreshed_quote = option_quote_map.get(
                str(option_security_id),
                {},
            )

            refreshed_ltp = quote_value(
                refreshed_quote,
                "live_price",
                "ltp",
                "last_price",
            )

            if refreshed_ltp > 0:
                current_result["entry"] = refreshed_ltp
                current_result["total_cost"] = (
                    refreshed_ltp * current_result["lot_size"]
                )

                new_levels = calculate_trade_levels(
                    current_result,
                    {},
                )

                current_result.update(new_levels)
                st.session_state.scan_result = current_result

        except PermissionError:
            show_expiry_message()
            expire_login()
            st.stop()


# ---------------------------------------------------------
# Full scan
# ---------------------------------------------------------

st.subheader("Best stock search")

scan_button = st.button(
    "Best Stock Find Karo",
    type="primary",
    use_container_width=True,
)

if scan_button:
    st.session_state.scan_result = None
    st.session_state.scan_table = None
    st.session_state.selected_chain = None
    st.session_state.selected_stock = None
    st.session_state.scan_message = ""

    total_stocks = len(universe)
    progress = st.progress(0)
    status = st.empty()

    quote_records = []
    batch_size = 50

    try:
        for start in range(0, total_stocks, batch_size):
            batch = universe.iloc[start:start + batch_size]
            batch_ids = batch["security_id"].astype(str).tolist()

            quotes = fetch_quotes(token, batch_ids)

            for _, row in batch.iterrows():
                security_id = str(row["security_id"])
                quote = quotes.get(security_id, {})

                if not quote:
                    continue

                live_price = quote_value(
                    quote,
                    "live_price",
                    "ltp",
                    "last_price",
                )

                if live_price <= 0:
                    continue

                signal = calculate_underlying_signal(quote)

                quote_records.append(
                    {
                        "symbol_name": row["symbol_name"],
                        "security_id": security_id,
                        "quote": quote,
                        "base_score": signal["base_score"],
                        "strength": signal["strength"],
                    }
                )

            done = min(start + len(batch), total_stocks)
            progress.progress(done / total_stocks)
            status.info(
                f"Scan ho raha hai: {done}/{total_stocks}"
            )

        if not quote_records:
            status.empty()
            progress.empty()
            st.session_state.scan_message = (
                "Real quote data nahi mila"
            )
        else:
            quote_records = sorted(
                quote_records,
                key=lambda item: (
                    item["strength"],
                    item["base_score"],
                ),
                reverse=True,
            )

            # Option-chain calls sirf top underlying candidates par,
            # taaki rate limit aur scan time control me rahe.
            shortlist = quote_records[:14]
            analyzed = []

            for index, item in enumerate(shortlist, start=1):
                status.info(
                    f"Option flow check ho raha hai: {index}/{len(shortlist)}"
                )

                try:
                    result, strikes, error = analyze_stock(
                        token=token,
                        symbol_name=item["symbol_name"],
                        security_id=item["security_id"],
                        quote=item["quote"],
                        fno_df=fno_df,
                        capital=capital,
                    )

                    if result is not None:
                        analyzed.append(
                            {
                                "result": result,
                                "strikes": strikes,
                            }
                        )

                except PermissionError:
                    raise
                except Exception:
                    continue

            analyzed = sorted(
                analyzed,
                key=lambda item: item["result"]["probability_score"],
                reverse=True,
            )

            status.empty()
            progress.empty()

            if not analyzed:
                st.session_state.scan_message = (
                    "Abhi koi best stock nahi mila, wait karo"
                )
            else:
                best_item = analyzed[0]
                top_items = analyzed[:5]

                st.session_state.scan_result = best_item["result"]
                st.session_state.selected_chain = best_item["strikes"]
                st.session_state.selected_stock = (
                    best_item["result"]["symbol_name"]
                )
                st.session_state.scan_table = pd.DataFrame(
                    [
                        result_to_table_row(item["result"])
                        for item in top_items
                    ]
                )
                st.session_state.last_scan_time = now_ist().strftime(
                    "%Y-%m-%d %H:%M:%S"
                )

    except PermissionError:
        progress.empty()
        status.empty()
        show_expiry_message()
        expire_login()
        st.stop()
    except Exception:
        progress.empty()
        status.empty()
        st.error("Scan complete nahi ho paya, dobara try karo")


if st.session_state.scan_message:
    st.warning(st.session_state.scan_message)


# ---------------------------------------------------------
# Display best result
# ---------------------------------------------------------

if st.session_state.scan_result is not None:
    best_result = st.session_state.scan_result
    render_result_card(best_result)

    st.subheader("Top 5 stocks")

    if st.session_state.scan_table is not None:
        st.dataframe(
            st.session_state.scan_table,
            use_container_width=True,
            hide_index=True,
        )

    st.subheader(
        f"{best_result['symbol_name']} ka option chain"
    )

    chain_table = build_chain_table(
        st.session_state.selected_chain,
        best_result["underlying_ltp"],
    )

    if chain_table.empty:
        st.warning("Option chain data nahi mila")
    else:
        st.dataframe(
            chain_table,
            use_container_width=True,
            hide_index=True,
        )

    if st.session_state.last_scan_time:
        st.caption(
            f"Last full scan: {st.session_state.last_scan_time} IST"
        )


# ---------------------------------------------------------
# Individual stock search
# ---------------------------------------------------------

st.divider()
st.subheader("Kisi ek stock ka signal dekho")

search_name = st.text_input(
    "Stock ka naam dalo",
    placeholder="Jaise RELIANCE ya TCS",
)

if st.button("Is stock ka signal nikalo"):
    search_normalized = normalize_text(search_name)

    if not search_normalized:
        st.error("Stock ka naam dalo")
    else:
        matched = universe[
            universe["symbol_name"].astype(str).map(
                lambda value: (
                    normalize_text(value) == search_normalized
                    or search_normalized in normalize_text(value)
                    or normalize_text(value) in search_normalized
                )
            )
        ]

        if matched.empty:
            st.error("Ye stock NSE F&O universe me nahi mila")
        else:
            row = matched.iloc[0]
            security_id = str(row["security_id"])

            try:
                quote_map = fetch_quotes(
                    token,
                    [security_id],
                )
                quote = quote_map.get(security_id, {})

                if not quote:
                    st.error("Is stock ka quote available nahi hai")
                else:
                    search_result, search_strikes, search_error = (
                        analyze_stock(
                            token=token,
                            symbol_name=str(row["symbol_name"]),
                            security_id=security_id,
                            quote=quote,
                            fno_df=fno_df,
                            capital=capital,
                        )
                    )

                    if search_result is None:
                        st.warning(
                            "Is stock me abhi strong option signal nahi hai"
                        )
                    else:
                        st.session_state.search_result = search_result

                    if search_error and search_result is None:
                        st.info(search_error)

            except PermissionError:
                show_expiry_message()
                expire_login()
                st.stop()
            except Exception:
                st.error("Is stock ka data nahi mila")


if st.session_state.search_result is not None:
    st.subheader("Aapke searched stock ka result")
    render_result_card(
        st.session_state.search_result,
        heading="Searched Stock Signal",
    )
