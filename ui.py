import pandas as pd
import streamlit as st


def money(value):
    return f"₹{float(value):,.2f}"


def result_row(result):
    return {
        "Stock": result["symbol_name"],
        "Action": f"BUY {result['direction']}",
        "Strike": result["strike"],
        "Expiry": result["expiry"],
        "Entry": money(result["entry"]),
        "Stop Loss": money(result["stop_loss"]),
        "Target 1": money(result["target_one"]),
        "Target 2": money(result["target_two"]),
        "Lot": result["lot_size"],
        "Total Paisa": money(result["total_cost"]),
        "R:R": f"1:{result['risk_reward']:.2f}",
        "Score": f"{result['probability_score']:.1f}%",
    }


def render_result(result, title):
    st.subheader(title)

    columns = st.columns(5)

    columns[0].metric(
        "Stock",
        result["symbol_name"],
    )

    columns[1].metric(
        "Action",
        f"BUY {result['direction']}",
    )

    columns[2].metric(
        "Strike",
        f"{result['strike']:,.2f}",
    )

    columns[3].metric(
        "Entry",
        money(result["entry"]),
    )

    columns[4].metric(
        "Score",
        f"{result['probability_score']:.1f}%",
    )

    columns = st.columns(5)

    columns[0].metric(
        "Stop Loss",
        money(result["stop_loss"]),
    )

    columns[1].metric(
        "Target 1",
        money(result["target_one"]),
    )

    columns[2].metric(
        "Target 2",
        money(result["target_two"]),
    )

    columns[3].metric(
        "Lot Size",
        result["lot_size"],
    )

    columns[4].metric(
        "Total Paisa",
        money(result["total_cost"]),
    )

    st.write(
        "**Kyu chuna:** "
        f"Price momentum ke basis par {result['direction']} signal bana, "
        f"OI change {result['oi_change']:,.0f} hai, "
        f"delta {result['delta']:.2f} hai."
    )


def chain_table(strikes, underlying_ltp):
    if not strikes:
        return pd.DataFrame()

    strikes_list = sorted(strikes.keys())

    if underlying_ltp > 0:
        atm_index = min(
            range(len(strikes_list)),
            key=lambda i: abs(
                strikes_list[i] - underlying_ltp
            ),
        )

        start = max(0, atm_index - 7)
        end = min(
            len(strikes_list),
            atm_index + 8,
        )

        strikes_list = strikes_list[start:end]

    rows = []

    for strike in strikes_list:
        data = strikes.get(strike, {})

        ce = data.get("ce", {})
        pe = data.get("pe", {})

        ce_oi = float(
            ce.get("oi", 0) or 0
        )

        ce_previous_oi = float(
            ce.get("previous_oi", 0) or 0
        )

        pe_oi = float(
            pe.get("oi", 0) or 0
        )

        pe_previous_oi = float(
            pe.get("previous_oi", 0) or 0
        )

        ce_greeks = ce.get("greeks", {})
        pe_greeks = pe.get("greeks", {})

        ce_delta = abs(
            float(ce_greeks.get("delta", 0) or 0)
        )

        pe_delta = abs(
            float(pe_greeks.get("delta", 0) or 0)
        )

        rows.append(
            {
                "Strike": strike,
                "CE LTP": ce.get("last_price", 0),
                "CE OI Change": ce_oi - ce_previous_oi,
                "PE LTP": pe.get("last_price", 0),
                "PE OI Change": pe_oi - pe_previous_oi,
                "IV": max(
                    float(ce.get("iv", 0) or 0),
                    float(pe.get("iv", 0) or 0),
                ),
                "Delta": max(
                    ce_delta,
                    pe_delta,
                ),
            }
        )

    return pd.DataFrame(rows)
