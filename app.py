import streamlit as st
from streamlit_autorefresh import st_autorefresh

from api_client import (
    AuthError,
    fetch_quotes,
    verify_token,
)
from config import (
    AUTO_REFRESH_MS,
    DEFAULT_CAPITAL,
    FORMULA_NAME,
    OPTION_CHAIN_CANDIDATES,
)
from instruments import (
    build_fno_universe,
    find_stock,
    load_all_instruments,
)
from strategy import analyze
from ui import chain_table, render_result, result_row


st.set_page_config(
    page_title="IND Option Scanner",
    page_icon="📈",
    layout="wide",
)


for key, value in {
    "token": "",
    "logged_in": False,
    "instruments": None,
    "universe": None,
    "best": None,
    "best_chain": None,
    "top": [],
    "searched": None,
    "searched_chain": None,
}.items():
    if key not in st.session_state:
        st.session_state[key] = value


def logout():
    st.session_state.clear()
    st.rerun()


if not st.session_state.logged_in:
    st.title("📈 IND F&O Option Scanner")

    token = st.text_input(
        "IND API Access Token dalo",
        type="password",
    )

    if st.button("Login", type="primary"):
        try:
            valid, message = verify_token(
                token.strip()
            )

            if not valid:
                st.error(message)
            else:
                st.session_state.token = token.strip()
                st.session_state.logged_in = True
                st.rerun()

        except AuthError:
            st.error(
                "Token expire ho gaya, naya token dalo"
            )

    st.stop()


token = st.session_state.token

try:
    if st.session_state.instruments is None:
        st.session_state.instruments = (
            load_all_instruments(token)
        )

    instruments = st.session_state.instruments

except AuthError:
    st.error(
        "Token expire ho gaya, naya token dalo"
    )

    if st.button("Login screen par jao"):
        logout()

    st.stop()

except Exception:
    st.error(
        "Instrument data nahi mila. Token aur API response check karo."
    )
    st.stop()


equity_df = instruments["equity"]
fno_df = instruments["fno"]

if st.session_state.universe is None:
    st.session_state.universe = build_fno_universe(
        equity_df,
        fno_df,
    )

universe = st.session_state.universe

if universe.empty:
    st.error(
        "F&O universe nahi bana. "
        "Equity aur F&O mapping fail hui."
    )
    st.info(
        "IND API ke latest CSV format me "
        "TRADING_SYMBOL/CUSTOM_SYMBOL use ho rahe hain."
    )
    st.stop()


with st.sidebar:
    st.header("Settings")

    capital = st.number_input(
        "Capital ₹",
        min_value=100.0,
        value=DEFAULT_CAPITAL,
        step=1000.0,
    )

    auto_refresh = st.toggle(
        "Best option ka LTP auto-refresh",
        value=False,
    )

    st.write(
        f"Mapped F&O stocks: {len(universe)}"
    )

    st.write(
        f"Formula: {FORMULA_NAME}"
    )

    if st.button("Logout"):
        logout()


if auto_refresh and st.session_state.best:
    st_autorefresh(
        interval=AUTO_REFRESH_MS,
        key="option_ltp_refresh",
    )

    best = st.session_state.best
    option_id = best.get("security_id", "")

    if option_id:
        try:
            option_quotes = fetch_quotes(
                token,
                [option_id],
            )

            option_quote = option_quotes.get(
                option_id,
                {},
            )

            new_ltp = option_quote.get(
                "live_price",
                0,
            )

            if new_ltp:
                best["entry"] = float(new_ltp)
                best["total_cost"] = (
                    float(new_ltp)
                    * float(best["lot_size"])
                )

                st.session_state.best = best

        except AuthError:
            st.error(
                "Token expire ho gaya, naya token dalo"
            )
            st.stop()


st.title("Full F&O Stock Scanner")

st.caption(
    "Pehle saare mapped F&O stocks ke quotes scan honge, "
    "phir selected candidates ki option chain check hogi."
)

if st.button(
    "Best Stock Find Karo",
    type="primary",
    use_container_width=True,
):
    st.session_state.best = None
    st.session_state.best_chain = None
    st.session_state.top = []

    progress = st.progress(0)
    status = st.empty()

    try:
        ids = universe[
            "security_id"
        ].astype(str).tolist()

        status.info(
            f"Quote scan ho raha hai: 0/{len(ids)}"
        )

        quotes = fetch_quotes(
            token,
            ids,
        )

        candidates = []

        for _, row in universe.iterrows():
            security_id = str(
                row["security_id"]
            )

            quote = quotes.get(
                security_id,
                {},
            )

            if quote:
                candidates.append(
                    {
                        "symbol_name": row["symbol_name"],
                        "security_id": security_id,
                        "quote": quote,
                    }
                )

        progress.progress(1.0)

        if not candidates:
            status.empty()
            st.error(
                "Live quotes nahi mile. Market open hai ya token valid hai?"
            )
        else:
            status.info(
                f"{len(candidates)} stocks ke quotes mile. "
                "Momentum shortlist ban rahi hai..."
            )

            # Underlying quotes poore universe ke hote hain.
            # Option-chain calls sirf strong candidates par hoti hain.
            candidates = candidates[
                :OPTION_CHAIN_CANDIDATES
            ]

            analysed = []

            for index, candidate in enumerate(
                candidates,
                1,
            ):
                status.info(
                    f"Option chain check: "
                    f"{index}/{len(candidates)} - "
                    f"{candidate['symbol_name']}"
                )

                try:
                    result, chain, error = analyze(
                        token=token,
                        symbol_name=candidate[
                            "symbol_name"
                        ],
                        equity_security_id=candidate[
                            "security_id"
                        ],
                        quote=candidate["quote"],
                        fno_df=fno_df,
                        capital=capital,
                    )

                    if result:
                        analysed.append(
                            {
                                "result": result,
                                "chain": chain,
                            }
                        )

                except AuthError:
                    raise

                except Exception:
                    continue

            analysed.sort(
                key=lambda item: item[
                    "result"
                ]["probability_score"],
                reverse=True,
            )

            status.empty()
            progress.empty()

            if not analysed:
                st.warning(
                    "Abhi koi strong option signal nahi mila, wait karo"
                )
            else:
                best = analysed[0]

                st.session_state.best = best["result"]
                st.session_state.best_chain = best["chain"]
                st.session_state.top = [
                    item["result"]
                    for item in analysed[:5]
                ]

    except AuthError:
        st.error(
            "Token expire ho gaya, naya token dalo"
        )

    except Exception:
        status.empty()
        progress.empty()
        st.error(
            "Scan error aaya. Dobara try karo."
        )


if st.session_state.best:
    render_result(
        st.session_state.best,
        "1 BEST STOCK",
    )

    st.subheader("Top 5 Stocks")

    rows = [
        result_row(result)
        for result in st.session_state.top
    ]

    st.dataframe(
        rows,
        use_container_width=True,
        hide_index=True,
    )

    st.subheader(
        f"{st.session_state.best['symbol_name']} Option Chain"
    )

    chain_df = chain_table(
        st.session_state.best_chain,
        st.session_state.best[
            "underlying_ltp"
        ],
    )

    st.dataframe(
        chain_df,
        use_container_width=True,
        hide_index=True,
    )


st.divider()
st.subheader("Ek stock ka alag signal dekho")

search_text = st.text_input(
    "Stock symbol dalo",
    placeholder="SWIGGY, RELIANCE, TCS, INFY",
)

if st.button(
    "Search Stock",
    key="search_stock_button",
):
    selected = find_stock(
        universe,
        search_text,
    )

    if selected is None:
        st.error(
            "Stock F&O universe me nahi mila"
        )
    else:
        try:
            symbol_name = str(
                selected["symbol_name"]
            )

            security_id = str(
                selected["security_id"]
            )

            quotes = fetch_quotes(
                token,
                [security_id],
            )

            quote = quotes.get(
                security_id,
                {},
            )

            if not quote:
                st.error(
                    "Is stock ka live quote nahi mila"
                )
            else:
                with st.spinner(
                    "Stock option chain check ho rahi hai..."
                ):
                    result, chain, error = analyze(
                        token=token,
                        symbol_name=symbol_name,
                        equity_security_id=security_id,
                        quote=quote,
                        fno_df=fno_df,
                        capital=capital,
                    )

                if result:
                    st.session_state.searched = result
                    st.session_state.searched_chain = chain
                else:
                    st.warning(
                        "Is stock me abhi strong signal nahi hai"
                    )

                    if error:
                        st.caption(error)

        except AuthError:
            st.error(
                "Token expire ho gaya, naya token dalo"
            )

        except Exception:
            st.error(
                "Stock data read nahi ho paya"
            )


if st.session_state.searched:
    render_result(
        st.session_state.searched,
        "SEARCHED STOCK SIGNAL",
    )

    searched_chain = chain_table(
        st.session_state.searched_chain,
        st.session_state.searched[
            "underlying_ltp"
        ],
    )

    st.dataframe(
        searched_chain,
        use_container_width=True,
        hide_index=True,
    )
