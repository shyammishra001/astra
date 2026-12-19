import re
from datetime import datetime

import pandas as pd

from api_client import download_csv


def clean_text(value):
    if value is None:
        return ""

    text = str(value).upper().strip()

    if text in {"NAN", "NONE", "NULL"}:
        return ""

    text = re.sub(r"[^A-Z0-9]+", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def compact_text(value):
    return clean_text(value).replace(" ", "")


def col(df, names):
    for name in names:
        if name in df.columns:
            return name

    return None


def load_all_instruments(token):
    return {
        "equity": download_csv(token, "equity"),
        "fno": download_csv(token, "fno"),
        "index": download_csv(token, "index"),
    }


def make_equity_aliases(row):
    aliases = []

    for name in [
        "SYMBOL_NAME",
        "TRADING_SYMBOL",
        "SYMBOL",
        "CUSTOM_SYMBOL",
        "SHORT_NAME",
        "SECURITY_NAME",
    ]:
        if name not in row.index:
            continue

        value = clean_text(row.get(name))

        if not value:
            continue

        aliases.append(value)

        without_suffix = re.sub(
            r"\b(LIMITED|LTD|CORPORATION|CORP|INDIA|IND)\b",
            "",
            value,
        )

        without_suffix = clean_text(without_suffix)

        if without_suffix:
            aliases.append(without_suffix)

    return list(dict.fromkeys(aliases))


def build_equity_lookup(equity_df):
    security_column = col(
        equity_df,
        ["SECURITY_ID", "SECURITYID"],
    )

    exchange_column = col(
        equity_df,
        ["EXCH", "EXCHANGE"],
    )

    lookup = {}

    if security_column is None:
        return lookup

    for _, row in equity_df.iterrows():
        exchange = (
            clean_text(row.get(exchange_column))
            if exchange_column
            else "NSE"
        )

        if exchange and exchange not in {
            "NSE",
            "NSE EQ",
            "NSE EQUITY",
        }:
            continue

        security_id = str(
            row.get(security_column, "")
        ).strip()

        if not security_id:
            continue

        for alias in make_equity_aliases(row):
            lookup[alias] = security_id
            lookup[compact_text(alias)] = security_id

    return lookup


def fno_symbol_candidates(row):
    candidates = []

    for name in [
        "SYMBOL_NAME",
        "UNDERLYING_SYMBOL",
        "UNDERLYING",
        "TRADING_SYMBOL",
        "CUSTOM_SYMBOL",
        "SYMBOL",
    ]:
        if name not in row.index:
            continue

        value = clean_text(row.get(name))

        if not value:
            continue

        candidates.append(value)

        # Examples handled:
        # SWIGGY 26DEC 500 CE
        # SWIGGY-26DEC-500-CE
        # RELIANCE26DEC2500CE
        parts = re.split(
            r"\s+|-|_",
            value,
        )

        if parts:
            candidates.append(parts[0])

        # Date/strike/option suffix remove
        base = re.split(
            r"\b\d{2}[A-Z]{3}\b|\b\d{6,}\b|\bCE\b|\bPE\b",
            value,
        )[0]

        base = clean_text(base)

        if base:
            candidates.append(base)

    return list(dict.fromkeys(candidates))


def resolve_equity_id(candidates, equity_lookup):
    for candidate in candidates:
        candidate_clean = clean_text(candidate)
        candidate_compact = compact_text(candidate)

        if candidate_clean in equity_lookup:
            return equity_lookup[candidate_clean]

        if candidate_compact in equity_lookup:
            return equity_lookup[candidate_compact]

    # Safe partial matching
    for candidate in candidates:
        compact_candidate = compact_text(candidate)

        if len(compact_candidate) < 4:
            continue

        for key, security_id in equity_lookup.items():
            compact_key = compact_text(key)

            if (
                compact_candidate == compact_key
                or compact_candidate in compact_key
                or compact_key in compact_candidate
            ):
                return security_id

    return None


def build_fno_universe(equity_df, fno_df):
    equity_lookup = build_equity_lookup(equity_df)

    records = []

    for _, row in fno_df.iterrows():
        candidates = fno_symbol_candidates(row)

        security_id = resolve_equity_id(
            candidates,
            equity_lookup,
        )

        if not security_id:
            continue

        display_name = candidates[0]

        records.append(
            {
                "symbol_name": display_name,
                "search_name": clean_text(display_name),
                "security_id": str(security_id),
            }
        )

    universe = pd.DataFrame(records)

    if universe.empty:
        return universe

    universe = universe.drop_duplicates(
        subset=["security_id"]
    )

    return universe.reset_index(drop=True)


def find_stock(universe, query):
    query_clean = clean_text(query)
    query_compact = compact_text(query)

    if not query_clean:
        return None

    exact = universe[
        universe["search_name"].map(
            lambda value: (
                clean_text(value) == query_clean
                or compact_text(value) == query_compact
            )
        )
    ]

    if not exact.empty:
        return exact.iloc[0]

    partial = universe[
        universe["search_name"].map(
            lambda value: (
                query_compact in compact_text(value)
                or compact_text(value) in query_compact
            )
        )
    ]

    if not partial.empty:
        return partial.iloc[0]

    return None


def fno_rows_for_symbol(fno_df, symbol_name):
    possible = [
        "SYMBOL_NAME",
        "UNDERLYING_SYMBOL",
        "UNDERLYING",
        "TRADING_SYMBOL",
        "CUSTOM_SYMBOL",
        "SYMBOL",
    ]

    rows = []

    target = compact_text(symbol_name)

    for _, row in fno_df.iterrows():
        candidates = fno_symbol_candidates(row)

        if any(
            target == compact_text(candidate)
            or target in compact_text(candidate)
            or compact_text(candidate) in target
            for candidate in candidates
        ):
            rows.append(row)

    if not rows:
        return pd.DataFrame()

    return pd.DataFrame(rows)


def nearest_expiry(fno_df, symbol_name):
    rows = fno_rows_for_symbol(
        fno_df,
        symbol_name,
    )

    if rows.empty:
        return None

    expiry_column = col(
        rows,
        ["EXPIRY_DATE", "EXPIRY"],
    )

    if expiry_column is None:
        return None

    today = datetime.now().date()
    valid_dates = []

    for value in rows[expiry_column].dropna().unique():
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

        if pd.isna(parsed):
            continue

        parsed_date = parsed.date()

        if parsed_date >= today:
            valid_dates.append(parsed_date)

    if not valid_dates:
        return None

    return min(valid_dates).strftime("%Y-%m-%d")


def get_lot_size(
    fno_df,
    symbol_name,
    option_type,
    strike,
    expiry,
):
    rows = fno_rows_for_symbol(
        fno_df,
        symbol_name,
    )

    if rows.empty:
        return 1.0

    option_column = col(
        rows,
        ["OPTION_TYPE", "OPTION"],
    )

    strike_column = col(
        rows,
        ["STRIKE_PRICE", "STRIKE"],
    )

    expiry_column = col(
        rows,
        ["EXPIRY_DATE", "EXPIRY"],
    )

    lot_column = col(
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
            .eq(option_type)
        ]

    if strike_column:
        strike_values = pd.to_numeric(
            filtered[strike_column],
            errors="coerce",
        )

        filtered = filtered[
            (strike_values - float(strike)).abs() <= 0.01
        ]

    if expiry_column:
        expiry_values = pd.to_datetime(
            filtered[expiry_column],
            errors="coerce",
        )

        target = pd.to_datetime(
            expiry,
            errors="coerce",
        )

        if not pd.isna(target):
            filtered = filtered[
                expiry_values.dt.date == target.date()
            ]

    if filtered.empty:
        return 1.0

    try:
        return max(
            1.0,
            float(filtered.iloc[0][lot_column]),
        )
    except Exception:
        return 1.0
