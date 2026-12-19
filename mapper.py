import re
import pandas as pd

LEGAL_SUFFIX_RE = re.compile(
    r"\b(LIMITED|LTD|CORPORATION|CORP|INDIA|IND|CO|COMPANY)\b"
)


def first_column(df, possible_names):
    for name in possible_names:
        if name in df.columns:
            return name
    return None


def clean_text(value):
    if value is None:
        return ""
    text = str(value).upper().strip()
    if text in {"NAN", "NONE", "NULL", ""}:
        return ""
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def compact_text(value):
    return clean_text(value).replace(" ", "")


def normalize_symbol(value):
    cleaned = clean_text(value)
    no_suffix = LEGAL_SUFFIX_RE.sub(" ", cleaned)
    return compact_text(no_suffix)


def build_equity_lookup(equity_df):
    exact_lookup = {}
    norm_lookup = {}

    if equity_df is None or equity_df.empty:
        return exact_lookup, norm_lookup

    sec_col = first_column(equity_df, ["SECURITY_ID", "SECURITYID", "TOKEN", "SCRIP_CODE"])
    exch_col = first_column(equity_df, ["EXCH", "EXCHANGE", "EXCH_ID"])
    series_col = first_column(equity_df, ["SERIES", "INSTRUMENT"])

    if not sec_col:
        return exact_lookup, norm_lookup

    sym_cols = [
        c for c in [
            "SYMBOL_NAME", "TRADING_SYMBOL", "SYMBOL",
            "SHORT_NAME", "SECURITY_NAME", "DISPLAY_NAME",
        ]
        if c in equity_df.columns
    ]

    for _, row in equity_df.iterrows():
        exch = compact_text(row.get(exch_col, "NSE")) if exch_col else "NSE"
        if exch and not exch.startswith("NSE"):
            continue

        if series_col:
            series = compact_text(row.get(series_col, ""))
            if series and series not in {"EQ", "NSEEQ", "EQUITY", ""}:
                continue

        sec_id = str(row.get(sec_col, "")).strip()
        if not sec_id or sec_id.lower() == "nan":
            continue

        for col in sym_cols:
            raw = row.get(col)
            c_txt = compact_text(raw)
            n_txt = normalize_symbol(raw)
            if c_txt:
                exact_lookup.setdefault(c_txt, sec_id)
            if n_txt:
                norm_lookup.setdefault(n_txt, sec_id)

    return exact_lookup, norm_lookup


def build_fno_universe(instruments):
    equity_df = instruments.get("equity", pd.DataFrame())
    fno_df = instruments.get("fno", pd.DataFrame())

    diag = {
        "equity_rows": 0 if equity_df is None else len(equity_df),
        "fno_rows": 0 if fno_df is None else len(fno_df),
        "equity_cols": [] if equity_df is None else list(equity_df.columns),
        "fno_cols": [] if fno_df is None else list(fno_df.columns),
        "unmapped_samples": [],
    }

    if equity_df is None or fno_df is None or equity_df.empty or fno_df.empty:
        return pd.DataFrame(), diag

    exact_lookup, norm_lookup = build_equity_lookup(equity_df)

    sym_col = first_column(
        fno_df,
        ["UNDERLYING_SYMBOL", "SYMBOL_NAME", "UNDERLYING", "SYMBOL", "TRADING_SYMBOL"],
    )
    under_sec_col = first_column(
        fno_df,
        ["UNDERLYING_SECURITY_ID", "UNDERLYING_SCRIP_ID", "UNDERLYING_TOKEN"],
    )

    if not sym_col:
        return pd.DataFrame(), diag

    rows = []
    unmapped = []

    for raw_sym in fno_df[sym_col].dropna().unique():
        sym = str(raw_sym).strip()
        if not sym:
            continue

        c_key = compact_text(sym)
        n_key = normalize_symbol(sym)
        sec_id = exact_lookup.get(c_key) or norm_lookup.get(n_key)

        if not sec_id and under_sec_col:
            sub = fno_df[fno_df[sym_col].astype(str).str.strip() == sym]
            cand = str(sub.iloc[0].get(under_sec_col, "")).strip()
            if cand and cand.lower() != "nan":
                sec_id = cand

        if not sec_id:
            unmapped.append(sym)
            continue

        rows.append({
            "symbol_name": sym,
            "search_name": clean_text(sym),
            "security_id": str(sec_id),
        })

    diag["unmapped_samples"] = unmapped[:15]

    if not rows:
        return pd.DataFrame(), diag

    universe = (
        pd.DataFrame(rows)
        .drop_duplicates(subset=["symbol_name"])
        .reset_index(drop=True)
    )
    return universe, diag
