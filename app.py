import io
import math
import re
import time

from collections import Counter, defaultdict
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st


# ============================================================
# ASTRA F&O V8
# ============================================================

st.set_page_config(
    page_title="ASTRA V8 | F&O Scanner",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

BASE = "https://api.indstocks.com"
IST = ZoneInfo("Asia/Kolkata")

NAME = "ASTRA F&O V8"
MIN_SCORE = 75
QUOTE_BATCH = 100
HISTORY_BATCH = 5

START_TIME = dtime(10, 0)
END_TIME = dtime(14, 55)
EXIT_TIME = dtime(15, 10)

S = st.session_state


# ============================================================
# DESIGN
# ============================================================

st.markdown(
    """
    <style>
    .block-container {
        padding-top: 1.8rem;
        padding-bottom: 3rem;
        max-width: 1500px;
    }

    .astra-header {
        background:linear-gradient(
            120deg,#071426,#123c5c,#075e54
        );
        padding:26px;
        border-radius:18px;
        color:white;
        margin-bottom:18px;
    }

    .astra-header h1 {
        color:white;
        font-size:32px;
        margin:0;
        padding:0;
    }

    .astra-header p {
        color:#b7f7e5;
        margin:8px 0 0 0;
    }

    [data-testid="stMetric"] {
        border:1px solid rgba(128,128,128,.25);
        border-radius:14px;
        padding:15px;
    }

    div.stButton > button {
        min-height:46px;
        border-radius:10px;
        font-weight:650;
    }

    [data-testid="stMetricValue"] {
        font-size:24px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ============================================================
# GENERAL UTILITIES
# ============================================================

def now():
    return datetime.now(IST)


def money(value):
    return f"₹{float(value):,.2f}"


def num(value, default=0.0):
    try:
        x = float(str(value).replace(",", "").strip())
        return x if math.isfinite(x) else default
    except (ValueError, TypeError):
        return default


def sid(value):
    text = str(value).strip()

    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".")[0]

    return text if text.isdigit() else ""


def clean(value):
    text = str(value).upper().strip()

    if text in {"", "NAN", "NONE", "NULL", "<NA>"}:
        return ""

    text = re.sub(r"\s+", " ", text)
    return text


def key(value):
    return re.sub(r"[^A-Z0-9]", "", clean(value))


def company_key(value):
    text = re.sub(
        r"\b(LIMITED|LTD|PVT|PRIVATE)\b",
        "",
        clean(value),
    )
    return key(text)


def safe_dict(value):
    return value if isinstance(value, dict) else {}


def chunks(values, size):
    for i in range(0, len(values), size):
        yield values[i:i + size]


def tick_up(price, tick):
    return round(math.ceil(price / tick - 1e-9) * tick, 5)


def tick_down(price, tick):
    return round(math.floor(price / tick + 1e-9) * tick, 5)


def trading_window():
    current = now()
    return (
        current.weekday() < 5
        and START_TIME <= current.time() < END_TIME
    )


# ============================================================
# SESSION AND ERRORS
# ============================================================

class AuthError(Exception):
    pass


class DataError(Exception):
    pass


class RateError(DataError):
    pass


def clear_results():
    for name in (
        "report",
        "single_report",
    ):
        S.pop(name, None)


def logout(expired=False):
    S.clear()

    if expired:
        S["expired"] = True

    st.rerun()


def pace():
    last = S.get("_last_call", 0.0)
    delay = 0.23 - (time.monotonic() - last)

    if delay > 0:
        time.sleep(delay)

    S["_last_call"] = time.monotonic()


# ============================================================
# INDSTOCKS CONNECTION
# ============================================================

def request(token, path, params=None, csv=False):
    if not token:
        raise AuthError()

    if "http_session" not in S:
        S.http_session = requests.Session()

    headers = {
        "Authorization": token,
        "Accept": "text/csv,*/*" if csv else "application/json",
    }

    for attempt in range(3):
        pace()

        try:
            response = S.http_session.get(
                BASE + path,
                headers=headers,
                params=params,
                timeout=(6, 65 if csv else 18),
                allow_redirects=False,
            )
        except requests.RequestException:
            if attempt == 2:
                raise DataError(
                    "IND server se connection nahi bana."
                )

            time.sleep(1 + attempt)
            continue

        status = response.status_code

        if status in (401, 403):
            raise AuthError()

        if status == 429:
            if attempt == 2:
                raise RateError(
                    "API limit aa gayi. Thodi der baad try karo."
                )

            wait = num(
                response.headers.get("Retry-After"),
                1.0 + attempt,
            )

            time.sleep(min(max(wait, 1), 8))
            continue

        if status >= 500:
            if attempt == 2:
                raise DataError(
                    f"IND server abhi available nahi hai ({status})."
                )

            time.sleep(1 + attempt)
            continue

        if status != 200:
            text = response.text[:500].lower()

            if status == 400 and any(
                word in text
                for word in (
                    "invalid token",
                    "expired token",
                    "token expired",
                    "unauthorized",
                )
            ):
                raise AuthError()

            if path == "/market/option-chain":
                raise DataError(
                    f"Expiry ya option chain nahi mili ({status})."
                )

            raise DataError(
                f"IND request accept nahi hui ({status})."
            )

        if csv:
            return response.content.decode(
                "utf-8-sig",
                errors="replace",
            )

        try:
            payload = response.json()
        except ValueError:
            raise DataError("IND se sahi JSON response nahi mila.")

        if not isinstance(payload, dict):
            raise DataError("IND response ka format sahi nahi hai.")

        if (
            payload.get("success") is False
            or str(payload.get("status", "")).lower() == "error"
        ):
            message = str(payload.get("message", "")).lower()

            if "token" in message or "unauthorized" in message:
                raise AuthError()

            raise DataError("IND ne request reject kar di.")

        return payload

    raise DataError("IND server se data nahi mila.")


# ============================================================
# INSTRUMENT MASTER
# ============================================================

def read_master(token, source):
    raw = request(
        token,
        "/market/instruments",
        {"source": source},
        csv=True,
    )

    if not raw.strip():
        raise DataError(f"{source} CSV khaali hai.")

    try:
        df = pd.read_csv(
            io.StringIO(raw),
            dtype=str,
            keep_default_na=False,
            low_memory=False,
        )
    except (ValueError, pd.errors.ParserError):
        raise DataError(f"{source} CSV read nahi hui.")

    df.columns = [
        re.sub(
            r"[^A-Z0-9]+",
            "_",
            str(c).strip().upper(),
        ).strip("_")
        for c in df.columns
    ]

    df = df.rename(
        columns={
            "EXCHANGE": "EXCH",
            "SECURITYID": "SECURITY_ID",
            "LOT_SIZE": "LOT_UNITS",
            "EXPIRY": "EXPIRY_DATE",
            "STRIKE": "STRIKE_PRICE",
        }
    )

    if df.empty:
        raise DataError(f"{source} instruments nahi mile.")

    return df


def require_columns(df, required, source):
    missing = sorted(set(required) - set(df.columns))

    if missing:
        raise DataError(
            f"{source} CSV me column nahi mila: "
            + ", ".join(missing)
            + ". Mile hue columns: "
            + ", ".join(df.columns[:28])
        )


def parse_expiry(value):
    value = clean(value)

    if not value:
        return None

    value = re.sub(r"\.0+$", "", value)

    try:
        if re.fullmatch(r"\d{13}", value):
            return datetime.fromtimestamp(
                int(value) / 1000,
                IST,
            ).date()

        if re.fullmatch(r"\d{10}", value):
            return datetime.fromtimestamp(
                int(value),
                IST,
            ).date()
    except (ValueError, OSError, OverflowError):
        return None

    value = value.split("T")[0]
    value = value.split(" ")[0]

    for fmt in (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y%m%d",
        "%d-%m-%Y",
        "%d-%b-%Y",
        "%d%b%Y",
        "%d%b%y",
        "%d-%b-%y",
        "%m/%d/%Y",
        "%d/%m/%Y",
    ):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue

    return None


def contract_base(value):
    text = clean(value)

    patterns = [
        r"^(.+?)[ -](?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2,4}[ -]",
        r"^(.+?)[ -]\d{1,2}[ -]?(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)",
        r"^(.+?)\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d",
        r"^(.+?)[ -]\d{4}-\d{2}-\d{2}",
    ]

    for pattern in patterns:
        match = re.match(pattern, text)

        if match:
            return match.group(1).strip("- ")

    return ""


@st.cache_data(
    ttl=3600,
    max_entries=8,
    show_spinner=False,
)
def build_master(token, today):
    equity = read_master(token, "equity")
    fno = read_master(token, "fno")

    require_columns(
        equity,
        ["EXCH", "SECURITY_ID", "TRADING_SYMBOL"],
        "Equity",
    )

    require_columns(
        fno,
        [
            "EXCH",
            "SECURITY_ID",
            "TRADING_SYMBOL",
            "OPTION_TYPE",
            "EXPIRY_DATE",
            "LOT_UNITS",
            "STRIKE_PRICE",
            "TICK_SIZE",
        ],
        "F&O",
    )

    original_eq = len(equity)
    original_fo = len(fno)

    equity = equity[
        equity["EXCH"].str.strip().str.upper().isin(
            ["NSE", "NSE_EQ"]
        )
    ].copy()

    fno = fno[
        fno["EXCH"].str.strip().str.upper().isin(
            ["NSE", "NFO", "NSE_FNO"]
        )
    ].copy()

    if "SERIES" in equity.columns:
        series = equity["SERIES"].str.upper().str.strip()

        if series.eq("EQ").any():
            equity = equity[series.eq("EQ")].copy()

    fno["OPTION_TYPE"] = (
        fno["OPTION_TYPE"].str.strip().str.upper()
    )

    fno = fno[
        fno["OPTION_TYPE"].isin(["CE", "PE"])
    ].copy()

    if "INSTRUMENT_NAME" in fno.columns:
        fno = fno[
            ~fno["INSTRUMENT_NAME"].str.upper().str.contains(
                "OPTIDX|INDEX",
                regex=True,
                na=False,
            )
        ].copy()

    if equity.empty or fno.empty:
        raise DataError(
            "NSE equity ya stock-option rows nahi mili. "
            f"Raw equity rows: {original_eq:,}, "
            f"F&O rows: {original_fo:,}."
        )

    aliases = defaultdict(set)
    company_aliases = defaultdict(set)
    cash_info = {}

    for row in equity.to_dict("records"):
        cash_id = sid(row.get("SECURITY_ID"))
        symbol = clean(row.get("TRADING_SYMBOL", ""))

        symbol = re.sub(r"[- ]EQ$", "", symbol)

        if not cash_id or not symbol:
            continue

        company = clean(
            row.get("CUSTOM_SYMBOL")
            or row.get("SYMBOL_NAME")
            or symbol
        )

        cash_info[cash_id] = {
            "symbol": symbol,
            "company": company,
        }

        for field in (
            symbol,
            row.get("SYMBOL_NAME", ""),
            row.get("CUSTOM_SYMBOL", ""),
        ):
            k = key(field)
            ck = company_key(field)

            if k:
                aliases[k].add(cash_id)

            if ck:
                company_aliases[ck].add(cash_id)

    for field in (
        "SYMBOL_NAME",
        "UNDERLYING_SCRIP_NAME",
        "CUSTOM_SYMBOL",
    ):
        if field not in fno.columns:
            fno[field] = ""

    dates = {
        value: parse_expiry(value)
        for value in fno["EXPIRY_DATE"].unique()
    }

    fno["_date"] = fno["EXPIRY_DATE"].map(dates)

    fno = fno[
        fno["_date"].map(
            lambda x: x is not None and not pd.isna(x)
            and x >= today
        )
    ].copy()

    if fno.empty:
        examples = list(dates.keys())[:4]

        raise DataError(
            "Valid expiry nahi mili. CSV expiry examples: "
            + ", ".join(map(str, examples))
        )

    fno["_base"] = (
        fno["SYMBOL_NAME"].str.upper().str.strip()
    )

    blank = fno["_base"].eq("")

    fno.loc[blank, "_base"] = (
        fno.loc[blank, "TRADING_SYMBOL"].map(contract_base)
    )

    fno = fno[fno["_base"].ne("")].copy()

    stocks = {}
    contracts = {}
    unmatched = []
    bad_contracts = 0

    for base, group in fno.groupby("_base", sort=False):
        first = group.iloc[0]

        candidates = [
            base,
            contract_base(first["TRADING_SYMBOL"]),
            contract_base(first["CUSTOM_SYMBOL"]),
            first["UNDERLYING_SCRIP_NAME"],
        ]

        cash_id = None

        for candidate in candidates:
            matches = aliases.get(key(candidate), set())

            if len(matches) == 1:
                cash_id = next(iter(matches))
                break

        if not cash_id:
            for candidate in candidates:
                matches = company_aliases.get(
                    company_key(candidate),
                    set(),
                )

                if len(matches) == 1:
                    cash_id = next(iter(matches))
                    break

        if not cash_id:
            unmatched.append(str(base))
            continue

        info = cash_info[cash_id]

        available = set()

        for row in group[
            [
                "SECURITY_ID",
                "OPTION_TYPE",
                "STRIKE_PRICE",
                "LOT_UNITS",
                "TICK_SIZE",
                "_date",
            ]
        ].itertuples(index=False, name=None):

            option_id, side, strike, lot, tick, expiry = row

            option_id = sid(option_id)
            lot = num(lot)
            strike = num(strike)
            tick = num(tick) / 100

            if (
                not option_id
                or lot < 1
                or not lot.is_integer()
                or strike <= 0
                or tick <= 0
            ):
                bad_contracts += 1
                continue

            expiry = expiry.isoformat()

            contracts[option_id] = {
                "cash_id": cash_id,
                "lot": int(lot),
                "side": side,
                "strike": strike,
                "tick": tick,
                "expiry": expiry,
            }

            available.add(expiry)

        if not available:
            continue

        if cash_id not in stocks:
            stocks[cash_id] = {
                "cash_id": cash_id,
                "symbol": info["symbol"],
                "company": info["company"],
                "base": base,
                "expiries": set(),
            }

        stocks[cash_id]["expiries"].update(available)

    for stock in stocks.values():
        stock["expiries"] = sorted(stock["expiries"])

    diagnostics = {
        "Equity CSV rows": original_eq,
        "F&O CSV rows": original_fo,
        "NSE cash IDs": len(cash_info),
        "Mapped stocks": len(stocks),
        "Valid option contracts": len(contracts),
        "Invalid contracts": bad_contracts,
        "Unmatched symbols": len(unmatched),
    }

    return stocks, contracts, diagnostics, unmatched


# ============================================================
# MARKET DATA
# ============================================================

def quotes(token, codes, ltp_only=False):
    if not codes:
        return {}

    path = (
        "/market/quotes/ltp"
        if ltp_only
        else "/market/quotes/full"
    )

    payload = request(
        token,
        path,
        {"scrip-codes": ",".join(dict.fromkeys(codes))},
    )

    return safe_dict(payload.get("data"))


def historical(token, codes, start, end):
    payload = request(
        token,
        "/market/historical/5minute",
        {
            "scrip-codes": ",".join(codes),
            "start_time": int(start.timestamp() * 1000),
            "end_time": int(end.timestamp() * 1000),
        },
    )

    if payload.get("success") is not True:
        raise DataError("5-minute candle data nahi mila.")

    return safe_dict(payload.get("data"))


def option_chain(token, stock, expiry):
    payload = request(
        token,
        "/market/option-chain",
        {
            "exchange": "NSE",
            "segment": "EQUITY",
            "underlying-scrip": stock["cash_id"],
            "expiry": expiry,
            "strike_count": 10,
        },
    )

    data = safe_dict(payload.get("data"))

    if data.get("expiry") and data["expiry"] != expiry:
        raise DataError("Option chain ki expiry match nahi hui.")

    spot = num(data.get("underlying_ltp"))
    raw = safe_dict(data.get("strikes"))

    strikes = {}

    for k, value in raw.items():
        strike = num(k)

        if strike > 0 and isinstance(value, dict):
            strikes[strike] = value

    if not strikes or spot <= 0:
        raise DataError("Option chain khaali hai.")

    return spot, dict(sorted(strikes.items()))


# ============================================================
# FIVE-MINUTE CANDLES
# ============================================================

def prepare_candles(raw, reference):
    raw = safe_dict(raw).get("candles")

    if not isinstance(raw, list) or not raw:
        return None

    df = pd.DataFrame(raw)

    required = ["ts", "o", "h", "l", "c", "v"]

    if not set(required).issubset(df.columns):
        return None

    df = df[required].copy()

    for col in required:
        df[col] = pd.to_numeric(
            df[col],
            errors="coerce",
        )

    df = df.dropna()

    if df.empty:
        return None

    df = (
        df.sort_values("ts")
        .drop_duplicates("ts", keep="last")
        .reset_index(drop=True)
    )

    df = df[
        (df["ts"] + 300 <= reference.timestamp())
        & (df["o"] > 0)
        & (df["c"] > 0)
        & (df["h"] >= df["l"])
        & (df["l"] > 0)
        & (df["v"] >= 0)
    ].copy()

    if len(df) < 9:
        return None

    last_ts = float(df["ts"].iloc[-1])

    age = reference.timestamp() - (last_ts + 300)

    if age < 0 or age > 360:
        return None

    if datetime.fromtimestamp(last_ts, IST).date() != reference.date():
        return None

    # Recent consecutive candles must not contain missing intervals.
    if not df["ts"].tail(9).diff().dropna().eq(300).all():
        return None

    return df.reset_index(drop=True)


# ============================================================
# ASTRA V8 STRATEGY
# ============================================================

def stock_signal(stock, quote, candles):
    if candles is None:
        return None, "Fresh candles nahi mili"

    df = candles.copy()

    price = num(quote.get("live_price"))

    day_open = num(
        quote.get("day_open", quote.get("open"))
    )

    if price <= 0 or day_open <= 0:
        return None, "Cash quote adhura hai"

    typical = (df["h"] + df["l"] + df["c"]) / 3

    volume_sum = float(df["v"].sum())

    if volume_sum <= 0:
        return None, "Volume nahi mila"

    vwap = float(
        (typical * df["v"]).sum() / volume_sum
    )

    ema5 = float(
        df["c"].ewm(
            span=5,
            adjust=False,
        ).mean().iloc[-1]
    )

    ema9 = float(
        df["c"].ewm(
            span=9,
            adjust=False,
        ).mean().iloc[-1]
    )

    previous_close = df["c"].shift(1)

    tr = pd.concat(
        [
            df["h"] - df["l"],
            (df["h"] - previous_close).abs(),
            (df["l"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr = float(tr.tail(14).mean())

    if not math.isfinite(atr) or atr <= 0:
        return None, "ATR nahi mila"

    last = df.iloc[-1]
    previous = df.iloc[-6:-1]

    close = float(last["c"])
    open_price = float(last["o"])
    high = float(last["h"])
    low = float(last["l"])

    previous_high = float(previous["h"].max())
    previous_low = float(previous["l"].min())

    average_volume = float(
        df["v"].iloc[-9:-1].median()
    )

    if average_volume <= 0:
        return None, "Volume comparison nahi hua"

    rvol = float(last["v"]) / average_volume

    body = abs(close - open_price) / max(
        high - low,
        0.000001,
    )

    bull = (
        close > vwap
        and price > vwap
        and ema5 > ema9
        and close > previous_high
        and price > previous_high
        and close > open_price
    )

    bear = (
        close < vwap
        and price < vwap
        and ema5 < ema9
        and close < previous_low
        and price < previous_low
        and close < open_price
    )

    if not bull and not bear:
        return None, "Breakout confirm nahi hua"

    side = "CE" if bull else "PE"
    direction = 1 if bull else -1

    if rvol < 1.10:
        return None, "Breakout volume kam hai"

    if body < 0.40:
        return None, "Candle weak hai"

    # Avoid chasing an already extended move.
    if abs(price - close) > 0.65 * atr:
        return None, "Entry se price door nikal gaya"

    if abs(price - vwap) > 4.5 * atr:
        return None, "Stock bahut zyada move kar chuka hai"

    momentum = direction * (price - day_open) / atr

    if momentum <= 0:
        return None, "Intraday direction match nahi hui"

    # Maximum underlying score: 85.
    score = 15 + 15 + 20

    score += 15 * min(rvol / 2.0, 1.0)
    score += 10 * min(momentum / 3.0, 1.0)
    score += 10 * min(body / 0.80, 1.0)

    return {
        "stock": stock,
        "symbol": stock["symbol"],
        "cash_id": stock["cash_id"],
        "side": side,
        "spot": price,
        "atr": atr,
        "vwap": vwap,
        "ema5": ema5,
        "ema9": ema9,
        "rvol": rvol,
        "body": body,
        "base_score": score,
        "breakout": previous_high if bull else previous_low,
        "last_close": close,
        "bar_end": int(last["ts"]) + 300,
    }, ""


# ============================================================
# OPTION SELECTION AND RISK
# ============================================================

def select_contract(
    signal,
    spot,
    strikes,
    expiry,
    contracts,
    capital,
    risk_budget,
):
    side = signal["side"]
    direction = 1 if side == "CE" else -1
    atr = signal["atr"]

    if direction * (spot - signal["breakout"]) <= 0:
        return None, "Breakout ab valid nahi hai"

    if abs(spot - signal["last_close"]) > atr * 0.75:
        return None, "Price entry zone se bahar hai"

    if now().timestamp() - signal["bar_end"] > 360:
        return None, "Signal purana ho gaya"

    ordered = sorted(
        strikes,
        key=lambda x: abs(x - spot),
    )

    options = []
    rejected = Counter()

    for strike in ordered:
        leg = safe_dict(
            strikes[strike].get(side.lower())
        )

        option_id = sid(leg.get("security_id"))

        contract = contracts.get(option_id)

        if not contract:
            rejected["Contract ID match nahi hui"] += 1
            continue

        if (
            contract["cash_id"] != signal["cash_id"]
            or contract["side"] != side
            or contract["expiry"] != expiry
            or abs(contract["strike"] - strike) > 0.001
        ):
            rejected["Contract details match nahi hui"] += 1
            continue

        lot = contract["lot"]
        tick = contract["tick"]

        ltp = num(leg.get("last_price"))

        bid = num(leg.get("top_bid_price"))
        ask = num(leg.get("top_ask_price"))

        volume = num(leg.get("volume"))
        oi = num(leg.get("oi"))
        iv = num(leg.get("iv"))

        delta = num(
            safe_dict(leg.get("greeks")).get("delta")
        )

        abs_delta = abs(delta)

        if (
            ltp <= 0
            or bid <= 0
            or ask < bid
            or ask <= 0
            or oi <= 0
            or volume <= 0
        ):
            rejected["Option liquidity nahi hai"] += 1
            continue

        if delta * direction <= 0:
            rejected["Delta match nahi hua"] += 1
            continue

        if not 0.35 <= abs_delta <= 0.70:
            rejected["Delta range se bahar"] += 1
            continue

        if iv <= 0:
            rejected["IV nahi mili"] += 1
            continue

        spread = ask - bid
        spread_pct = spread / ask

        if spread_pct > 0.025:
            rejected["Bid-ask spread zyada hai"] += 1
            continue

        if abs(ltp - ask) / ask > 0.05:
            rejected["Option LTP aur ask me bada antar"] += 1
            continue

        entry = tick_up(ask, tick)
        total = entry * lot

        if total > capital or ltp * lot > capital:
            rejected["Capital kam hai"] += 1
            continue

        # Delta approximation of stock ATR movement.
        # Minimum risk buffer includes spread and tick.
        risk_per_unit = max(
            0.90 * atr * abs_delta,
            2.0 * spread,
            3.0 * tick,
        )

        stop = tick_down(
            entry - risk_per_unit,
            tick,
        )

        if stop <= 0 or stop >= entry:
            rejected["SL valid nahi hai"] += 1
            continue

        actual_risk = entry - stop

        if actual_risk / entry > 0.30:
            rejected["Premium risk zyada hai"] += 1
            continue

        planned_loss = actual_risk * lot

        if planned_loss > risk_budget:
            rejected["Risk budget se bahar"] += 1
            continue

        target1 = tick_up(
            entry + 1.50 * actual_risk,
            tick,
        )

        target2 = tick_up(
            entry + 2.50 * actual_risk,
            tick,
        )

        liquidity_score = 8 * max(
            0,
            1 - spread_pct / 0.025,
        )

        delta_score = 7 * max(
            0,
            1 - abs(abs_delta - 0.52) / 0.20,
        )

        score = min(
            100,
            signal["base_score"]
            + liquidity_score
            + delta_score,
        )

        if score < MIN_SCORE:
            rejected["Setup score kam hai"] += 1
            continue

        previous_oi = leg.get("previous_oi")

        oi_change = (
            oi - num(previous_oi)
            if previous_oi is not None
            else None
        )

        options.append({
            **signal,
            "spot": spot,
            "option_id": option_id,
            "expiry": expiry,
            "strike": strike,
            "entry": entry,
            "ltp": ltp,
            "bid": bid,
            "ask": ask,
            "stop": stop,
            "t1": target1,
            "t2": target2,
            "lot": lot,
            "cost": total,
            "loss": planned_loss,
            "profit1": (target1 - entry) * lot,
            "profit2": (target2 - entry) * lot,
            "rr1": (target1 - entry) / actual_risk,
            "rr2": (target2 - entry) / actual_risk,
            "score": score,
            "delta": delta,
            "iv": iv,
            "volume": volume,
            "oi": oi,
            "oi_change": oi_change,
            "spread_pct": spread_pct * 100,
            "scan_time": now(),
        })

    if not options:
        reason = (
            rejected.most_common(1)[0][0]
            if rejected
            else "Suitable option nahi mila"
        )

        return None, reason

    best = max(
        options,
        key=lambda x: (
            x["score"],
            -x["spread_pct"],
            x["volume"],
        ),
    )

    return best, ""


# ============================================================
# FULL UNIVERSE SCAN
# ============================================================

def run_scan(
    token,
    stocks,
    contracts,
    capital,
    risk_budget,
):
    reference = now()

    progress = st.progress(0)
    status = st.empty()

    report = {
        "total": len(stocks),
        "quoted": 0,
        "history": 0,
        "signals": 0,
        "chains": 0,
        "picks": [],
        "issues": Counter(),
        "time": reference,
        "capital": capital,
        "risk_budget": risk_budget,
        "partial": False,
    }

    try:
        all_codes = [
            "NSE_" + cash_id
            for cash_id in stocks
        ]

        quote_map = {}

        completed = 0

        # Step 1: All mapped cash-market instruments.
        for batch in chunks(all_codes, QUOTE_BATCH):
            status.info(
                f"Stock scan ho raha hai: "
                f"{completed}/{len(all_codes)}"
            )

            try:
                quote_map.update(
                    quotes(token, batch)
                )
            except RateError:
                raise
            except DataError as exc:
                report["issues"][str(exc)] += len(batch)
                report["partial"] = True

            completed += len(batch)

            progress.progress(
                0.15 * completed / len(all_codes)
            )

        valid = [
            code
            for code in all_codes
            if num(
                safe_dict(quote_map.get(code)).get("live_price")
            ) > 0
        ]

        report["quoted"] = len(valid)

        missing = len(all_codes) - len(valid)

        if missing:
            report["issues"]["Cash quote nahi mila"] += missing
            report["partial"] = True

        if not valid:
            raise DataError(
                "Kisi bhi stock ka valid quote nahi mila."
            )

        start = reference.replace(
            hour=9,
            minute=15,
            second=0,
            microsecond=0,
        )

        signals = []
        completed = 0

        # Step 2: Every valid stock receives candle analysis.
        # No arbitrary first-35 or top-35 restriction.
        for batch in chunks(valid, HISTORY_BATCH):
            status.info(
                f"5-minute candles check ho rahi hain: "
                f"{completed}/{len(valid)}"
            )

            try:
                history = historical(
                    token,
                    batch,
                    start,
                    reference,
                )
            except RateError:
                raise
            except DataError as exc:
                report["issues"][str(exc)] += len(batch)
                report["partial"] = True
                history = {}

            for code in batch:
                cash_id = code.split("_", 1)[1]
                stock = stocks[cash_id]

                try:
                    candles = prepare_candles(
                        history.get(code),
                        reference,
                    )

                    if candles is None:
                        report["issues"][
                            "Fresh 5-minute candles nahi mili"
                        ] += 1
                        continue

                    report["history"] += 1

                    signal, reason = stock_signal(
                        stock,
                        safe_dict(quote_map.get(code)),
                        candles,
                    )

                    if signal:
                        signals.append(signal)
                    else:
                        report["issues"][reason] += 1

                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    OverflowError,
                    IndexError,
                ):
                    report["issues"][
                        "Candle format sahi nahi hai"
                    ] += 1
                    report["partial"] = True

            completed += len(batch)

            progress.progress(
                0.15 + 0.60 * completed / len(valid)
            )

        if report["history"] < len(valid):
            report["partial"] = True

        if report["history"] == 0:
            raise DataError(
                "Aaj ki fresh candles nahi mili. "
                "Market holiday, data delay ya historical access check karo."
            )

        signals.sort(
            key=lambda x: x["base_score"],
            reverse=True,
        )

        report["signals"] = len(signals)

        results = []

        # Step 3: All confirmed setups get option-chain analysis.
        for i, signal in enumerate(signals, 1):
            if not trading_window():
                raise DataError(
                    "Fresh entry ka samay khatam ho gaya."
                )

            stock = signal["stock"]

            status.info(
                f"Option chain: {i}/{len(signals)}"
                f" • {stock['symbol']}"
            )

            expiry = stock["expiries"][0]

            # Avoid the special risk of same-day stock expiry.
            if expiry == now().date().isoformat():
                if len(stock["expiries"]) < 2:
                    report["issues"][
                        "Aaj expiry hai, next expiry nahi mili"
                    ] += 1
                    continue

                expiry = stock["expiries"][1]

            try:
                spot, chain = option_chain(
                    token,
                    stock,
                    expiry,
                )

                report["chains"] += 1

                selected, reason = select_contract(
                    signal,
                    spot,
                    chain,
                    expiry,
                    contracts,
                    capital,
                    risk_budget,
                )

                if selected:
                    results.append({
                        "result": selected,
                        "chain": chain,
                    })
                else:
                    report["issues"][reason] += 1

            except RateError:
                raise

            except DataError as exc:
                report["issues"][str(exc)] += 1
                report["partial"] = True

            except (
                TypeError,
                ValueError,
                KeyError,
                OverflowError,
            ):
                report["issues"][
                    "Option data ka format sahi nahi hai"
                ] += 1
                report["partial"] = True

            progress.progress(
                0.75 + 0.25 * i / max(len(signals), 1)
            )

        results.sort(
            key=lambda x: (
                x["result"]["score"],
                -x["result"]["spread_pct"],
            ),
            reverse=True,
        )

        fresh_results = []

        for item in results:
            r = item["result"]

            if now().timestamp() - r["bar_end"] <= 360:
                fresh_results.append(item)
            else:
                report["issues"][
                    "Scan ke dauran signal purana ho gaya"
                ] += 1

        report["picks"] = fresh_results[:5]
        report["time"] = now()

        return report

    finally:
        status.empty()
        progress.empty()


# ============================================================
# RESULT TABLES
# ============================================================

def option_table(chain):
    rows = []

    for strike, data in sorted(chain.items()):
        row = {"Strike": strike}

        for side in ("CE", "PE"):
            leg = safe_dict(
                data.get(side.lower())
            )

            greeks = safe_dict(
                leg.get("greeks")
            )

            oi = leg.get("oi")
            previous = leg.get("previous_oi")

            row[f"{side} LTP"] = (
                num(leg["last_price"])
                if num(leg.get("last_price")) > 0
                else None
            )

            row[f"{side} OI Change"] = (
                num(oi) - num(previous)
                if oi is not None and previous is not None
                else None
            )

            row[f"{side} IV"] = (
                num(leg["iv"])
                if leg.get("iv") is not None
                else None
            )

            row[f"{side} Delta"] = (
                num(greeks["delta"])
                if greeks.get("delta") is not None
                else None
            )

        rows.append(row)

    return pd.DataFrame(rows)


def summary_row(r):
    return {
        "Stock": r["symbol"],
        "Action": "BUY " + r["side"],
        "Strike": r["strike"],
        "Expiry": r["expiry"],
        "Entry": money(r["entry"]),
        "SL": money(r["stop"]),
        "Target 1": money(r["t1"]),
        "Target 2": money(r["t2"]),
        "Lot": r["lot"],
        "Total Paisa": money(r["cost"]),
        "Planned Loss": money(r["loss"]),
        "Profit T1": money(r["profit1"]),
        "Profit T2": money(r["profit2"]),
        "R:R": f"1:{r['rr1']:.2f}",
        "Score": round(r["score"], 1),
    }


def metric_row(items):
    cols = st.columns(len(items))

    for c, item in zip(cols, items):
        c.metric(item[0], item[1])


# ============================================================
# LIVE OPTION MONITOR
# ============================================================

def live_monitor(r, auto):
    interval = "15s" if auto else None

    @st.fragment(run_every=interval)
    def monitor():
        current = now()

        if current.date() != r["scan_time"].date():
            st.warning("Purana signal hai. Naya scan karo.")
            return

        if current.time() >= EXIT_TIME:
            st.warning(
                "Intraday monitoring ka samay khatam. "
                "Open position broker me check karo."
            )
            return

        code = "NFO_" + r["option_id"]

        try:
            q = quotes(
                S.token,
                [code],
                ltp_only=True,
            )

            live = num(
                safe_dict(q.get(code)).get("live_price")
            )

            if live <= 0:
                st.warning("Option ka fresh LTP nahi mila.")
                return

            diff = (live - r["entry"]) * r["lot"]

            a, b, c = st.columns(3)

            a.metric("Abhi ka option LTP", money(live))

            b.metric(
                "Entry se fark / lot",
                money(diff),
            )

            c.metric(
                "Update IST",
                current.strftime("%H:%M:%S"),
            )

            if live <= r["stop"]:
                st.error(
                    "🔴 LTP stop-loss par ya uske neeche hai."
                )
            elif live >= r["t2"]:
                st.success(
                    "🟢 LTP Target 2 par ya uske upar hai."
                )
            elif live >= r["t1"]:
                st.success(
                    "🟢 LTP Target 1 par ya uske upar hai."
                )
            elif (
                current.timestamp() - r["bar_end"] > 360
                or not trading_window()
            ):
                st.warning(
                    "Fresh entry signal expire ho gaya. "
                    "Naya scan karo."
                )
            elif live > r["entry"]:
                st.info(
                    "Price entry se upar hai. Chase mat karo."
                )
            else:
                st.info(
                    "Entry se pehle breakout aur live ask dobara check karo."
                )

        except AuthError:
            logout(True)

        except DataError as exc:
            st.warning(str(exc))

    monitor()


# ============================================================
# DISPLAY RECOMMENDATION
# ============================================================

def render_report(report, auto=False, single=False):
    metric_row([
        ("Stocks", report["total"]),
        ("Quotes mile", report["quoted"]),
        ("Candles analyse hui", report["history"]),
        ("Breakout mile", report["signals"]),
        ("Chain mili", report["chains"]),
    ])

    st.caption(
        "Scan time: "
        + report["time"].strftime("%d-%m-%Y %H:%M:%S IST")
    )

    if report["partial"]:
        st.warning(
            "Kuch stocks ka data nahi mila. "
            "Ranking available data ke hisaab se hai."
        )

    picks = report["picks"]

    if not picks:
        if report["signals"] and not report["chains"]:
            st.error(
                "Breakout mile, lekin valid option chain nahi mili."
            )
        else:
            st.warning(
                "Abhi koi best stock nahi mila, wait karo"
            )

        if report["issues"]:
            st.write("**Trade kyu nahi mila?**")

            for reason, count in report["issues"].most_common(6):
                st.write(f"• {reason}: {count}")

        return

    best = picks[0]["result"]

    age = now().timestamp() - best["bar_end"]

    if (
        age > 360
        or not trading_window()
        or now().date() != best["scan_time"].date()
    ):
        st.warning(
            "Yeh purane scan ka setup hai. "
            "Fresh entry ke liye dobara scan karo."
        )

    title = (
        "Aapke stock ka setup"
        if single
        else "🏆 1 BEST STOCK"
    )

    st.header(title)

    st.subheader(
        f"{best['symbol']}  •  BUY "
        f"{best['strike']:g} {best['side']}"
    )

    st.caption(
        f"Expiry: {best['expiry']}  |  "
        f"Formula: {NAME}  |  "
        f"Stock LTP: {money(best['spot'])}"
    )

    metric_row([
        ("Entry limit", money(best["entry"])),
        ("🔴 Stop Loss", money(best["stop"])),
        ("🟢 Target 1", money(best["t1"])),
        ("🟢 Target 2", money(best["t2"])),
    ])

    metric_row([
        ("Setup Score", f"{best['score']:.1f}/100"),
        ("Lot Size", str(best["lot"])),
        ("Total Paisa", money(best["cost"])),
        ("Planned Loss", money(best["loss"])),
    ])

    metric_row([
        ("T1 Profit / lot", money(best["profit1"])),
        ("T2 Profit / lot", money(best["profit2"])),
        ("Risk : Reward T1", f"1:{best['rr1']:.2f}"),
        ("Risk : Reward T2", f"1:{best['rr2']:.2f}"),
    ])

    st.progress(best["score"] / 100)

    direction = (
        "upar" if best["side"] == "CE" else "neeche"
    )

    st.markdown("### Kyu chuna?")

    st.write(
        f"1. Stock VWAP {money(best['vwap'])} ke {direction} "
        "hai aur EMA trend confirm hai."
    )

    st.write(
        f"2. Pichhli 5 candles ka level "
        f"{money(best['breakout'])} break hua. "
        f"Volume {best['rvol']:.2f}x hai."
    )

    st.write(
        f"3. Delta {best['delta']:.2f}, "
        f"IV {best['iv']:.2f}% aur "
        f"spread {best['spread_pct']:.2f}% hai."
    )

    st.info(
        "Entry ek limit-price reference hai. "
        "Stock ka breakout valid rehna chahiye. "
        "Entry se mehenga option chase mat karo."
    )

    st.caption(
        "Ek lot ke hisaab se calculation hai. "
        "Brokerage, tax aur slippage shamil nahi hain. "
        "Actual loss planned SL se zyada ho sakta hai."
    )

    if not single:
        st.divider()
        st.subheader("📡 Best option ka live status")

        live_monitor(best, auto)

    if not single:
        st.divider()
        st.subheader("Top 5 qualifying stocks")

        st.dataframe(
            pd.DataFrame(
                [
                    summary_row(item["result"])
                    for item in picks
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )

    st.subheader(
        f"{best['symbol']} • Option Chain"
    )

    st.dataframe(
        option_table(picks[0]["chain"]),
        use_container_width=True,
        hide_index=True,
    )

    with st.expander("Research details dekho"):
        st.write(
            f"ATR: {best['atr']:.3f}"
        )
        st.write(
            f"EMA 5: {best['ema5']:.2f}"
        )
        st.write(
            f"EMA 9: {best['ema9']:.2f}"
        )
        st.write(
            f"Option LTP at scan: {money(best['ltp'])}"
        )
        st.write(
            f"Best Bid: {money(best['bid'])}"
        )
        st.write(
            f"Best Ask: {money(best['ask'])}"
        )
        st.write(
            f"Option Volume: {best['volume']:,.0f}"
        )
        st.write(
            f"Open Interest: {best['oi']:,.0f}"
        )

        if best["oi_change"] is not None:
            st.write(
                f"OI Change: {best['oi_change']:,.0f}"
            )


# ============================================================
# HEADER
# ============================================================

st.markdown(
    """
    <div class="astra-header">
        <h1>📈 ASTRA F&O V8</h1>
        <p>Intraday Research • Momentum • Risk Control</p>
    </div>
    """,
    unsafe_allow_html=True,
)


# ============================================================
# LOGIN
# ============================================================

if not S.get("token"):
    if S.pop("expired", False):
        st.error("Token expire ho gaya, naya token dalo")

    left, middle, right = st.columns([1, 2, 1])

    with middle:
        st.subheader("🔐 INDstocks Login")

        with st.form(
            "login_form",
            clear_on_submit=True,
        ):
            token_input = st.text_input(
                "IND API Access Token dalo",
                type="password",
            )

            login = st.form_submit_button(
                "Login",
                type="primary",
                use_container_width=True,
            )

        if login:
            token_input = token_input.strip()

            if (
                not token_input
                or any(x.isspace() for x in token_input)
            ):
                st.error("Sahi access token dalo.")

            else:
                try:
                    with st.spinner("Token verify ho raha hai..."):
                        profile = request(
                            token_input,
                            "/user/profile",
                        )

                    data = safe_dict(profile.get("data"))

                    if (
                        profile.get("status") != "success"
                        or not data.get("user_id")
                    ):
                        raise DataError(
                            "Profile verify nahi hua."
                        )

                    S.token = token_input
                    S.fno_enabled = data.get(
                        "is_nse_fno_onboarded"
                    )

                    st.rerun()

                except AuthError:
                    st.error(
                        "Token galat hai ya expire ho gaya."
                    )

                except DataError as exc:
                    st.error(str(exc))

        st.caption(
            "Token sirf current session ke liye hai. "
            "App automatic order place nahi karta."
        )

    st.stop()


# ============================================================
# SIDEBAR
# ============================================================

with st.sidebar:
    st.header("⚙️ Settings")

    capital = st.number_input(
        "Total Capital ₹",
        min_value=100.0,
        value=5000.0,
        step=1000.0,
        key="capital_input",
        on_change=clear_results,
    )

    risk_budget = st.number_input(
        "Ek trade me planned risk ₹",
        min_value=10.0,
        value=500.0,
        step=50.0,
        key="risk_input",
        on_change=clear_results,
    )

    risk_budget = min(risk_budget, capital)

    st.caption(
        f"Capital ka planned risk: "
        f"{100 * risk_budget / capital:.2f}%"
    )

    auto = st.toggle(
        "15 second LTP refresh",
        value=True,
    )

    st.divider()

    st.write("**Formula:** ASTRA V8")
    st.write("**Minimum score:** 75/100")
    st.write("**Candle:** 5 minute")
    st.write("**Fresh entry:** 10:00–14:55 IST")
    st.write("**Time exit:** 15:10 IST")

    if st.button(
        "Stock list dobara load karo",
        use_container_width=True,
    ):
        build_master.clear(
            S.token,
            now().date(),
        )

        S.pop("master", None)
        S.pop("master_loaded", None)
        clear_results()
        st.rerun()

    if st.button(
        "Logout",
        use_container_width=True,
    ):
        logout()


# ============================================================
# DASHBOARD
# ============================================================

if S.get("fno_enabled") is False:
    st.warning(
        "IND profile me NSE F&O trading active nahi dikh rahi."
    )

current = now()

st.caption(
    current.strftime("%A • %d %B %Y • %H:%M:%S IST")
)

if trading_window():
    st.success(
        "🟢 Scanner ki entry window active hai. "
        "Fresh market data milne par hi signal banega."
    )
else:
    st.info(
        "🔵 Fresh trading signal ka samay "
        "Monday–Friday 10:00 se 14:55 IST hai. "
        "Abhi stock list aur mapping check kar sakte ho."
    )

if (
    "master" in S
    and (
        S.master_loaded.date() != current.date()
        or (current - S.master_loaded).total_seconds() > 3600
    )
):
    S.pop("master", None)
    clear_results()


def ensure_master():
    if "master" not in S:
        with st.spinner(
            "IND se stock list aur option contracts load ho rahe hain..."
        ):
            S.master = build_master(
                S.token,
                now().date(),
            )
            S.master_loaded = now()

    return S.master


load_button = st.button(
    "📥 F&O Stock List Load / Check Karo",
    use_container_width=True,
)

scan_button = st.button(
    "🔍 BEST STOCK FIND KARO",
    type="primary",
    use_container_width=True,
)

if load_button or scan_button:
    try:
        stocks, contracts, diagnostics, unmatched = (
            ensure_master()
        )

        if not stocks:
            st.error(
                "F&O mapping nahi bani. "
                "Neeche mapping report dekho."
            )

        elif scan_button:
            S.pop("report", None)

            if not trading_window():
                st.warning(
                    "Abhi fresh entry ka samay nahi hai. "
                    "Purane market data par BUY signal nahi denge."
                )
            else:
                S.report = run_scan(
                    S.token,
                    stocks,
                    contracts,
                    capital,
                    risk_budget,
                )

    except AuthError:
        logout(True)

    except DataError as exc:
        st.error(str(exc))

    except Exception as exc:
        st.error(
            "Stock list ya scan process complete nahi hua. "
            f"Error category: {type(exc).__name__}"
        )


# ============================================================
# MAPPING SUMMARY AND SEARCH
# ============================================================

if "master" in S:
    stocks, contracts, diagnostics, unmatched = S.master

    st.caption(
        f"NSE F&O stocks mapped: {len(stocks):,}  |  "
        f"Option contracts: {len(contracts):,}"
    )

    if len(stocks) < 200:
        st.warning(
            f"Abhi {len(stocks)} stocks map hue hain. "
            "200+ ki coverage confirm nahi hui. "
            "Mapping report dekho."
        )

    with st.expander(
        "Stock list aur mapping report",
        expanded=not bool(stocks),
    ):
        for label, value in diagnostics.items():
            st.write(f"{label}: {value:,}")

        if unmatched:
            st.write(
                "Match nahi hone wale symbols:"
            )
            st.code(", ".join(unmatched[:100]))

        if stocks:
            inventory = pd.DataFrame([
                {
                    "Stock": x["symbol"],
                    "Company": x["company"],
                    "Cash ID": x["cash_id"],
                    "Nearest Expiry": x["expiries"][0],
                }
                for x in stocks.values()
            ]).sort_values("Stock")

            st.dataframe(
                inventory,
                hide_index=True,
                use_container_width=True,
            )

            st.download_button(
                "Mapped stock list download karo",
                data=inventory.to_csv(
                    index=False
                ).encode("utf-8-sig"),
                file_name="astra_stock_list.csv",
                mime="text/csv",
            )

    if S.get("report"):
        render_report(
            S.report,
            auto=auto,
        )

    if stocks:
        st.divider()
        st.header("🔎 Apna stock search karo")

        stock_ids = sorted(
            stocks.keys(),
            key=lambda x: stocks[x]["symbol"],
        )

        def stock_label(cash_id):
            item = stocks[cash_id]

            return (
                f"{item['symbol']} — "
                f"{item['company']} — "
                f"{item['base']}"
            )

        selected_id = st.selectbox(
            "Stock ka naam ya symbol type karo",
            options=stock_ids,
            index=None,
            format_func=stock_label,
            placeholder="Stock search karo...",
            key="selected_stock",
            on_change=lambda: S.pop(
                "single_report",
                None,
            ),
        )

        individual_button = st.button(
            "Is Stock Ka Analysis Karo",
            use_container_width=True,
        )

        if individual_button:
            S.pop("single_report", None)

            if not selected_id:
                st.warning("Pehle stock select karo.")

            elif not trading_window():
                st.info(
                    "Fresh analysis ke liye entry window me scan karo."
                )

            else:
                try:
                    S.single_report = run_scan(
                        S.token,
                        {
                            selected_id: stocks[selected_id]
                        },
                        contracts,
                        capital,
                        risk_budget,
                    )

                except AuthError:
                    logout(True)

                except DataError as exc:
                    st.error(str(exc))

                except Exception as exc:
                    st.error(
                        "Stock analysis complete nahi hua. "
                        f"Error category: {type(exc).__name__}"
                    )

        if S.get("single_report"):
            render_report(
                S.single_report,
                auto=False,
                single=True,
            )


st.divider()

st.caption(
    "ASTRA V8 • Sirf research aur paper trading ke liye. "
    "Setup score win probability nahi hai. "
    "Option buying me poora premium loss ho sakta hai. "
    "Website automatic buy/sell ya stop-loss order nahi lagati."
)
