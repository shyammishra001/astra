import streamlit as st
from config import STATE_DEFAULTS, inject_styles
from api_client import download_instruments, api_get, authorization_error
from mapper import build_fno_universe
from ui_components import render_login, render_sidebar, render_scanner_and_search

st.set_page_config(page_title="IND F&O Option Scanner", page_icon="📈", layout="wide")
inject_styles()

for k, v in STATE_DEFAULTS.items():
    st.session_state.setdefault(k, v)

if not st.session_state.logged_in:
    render_login(api_get, authorization_error)
    st.stop()

token = st.session_state.token
try:
    if st.session_state.instruments is None:
        st.session_state.instruments = download_instruments(token)
except PermissionError:
    st.session_state.clear()
    st.error("Token expire ho gaya, naya token dalo")
    st.stop()
except Exception as exc:
    st.error(f"Instrument data load error: {exc}")
    st.stop()

instruments = st.session_state.instruments
if st.session_state.universe is None:
    universe, diag = build_fno_universe(instruments)
    st.session_state.universe = universe
    st.session_state.mapping_diag = diag

universe = st.session_state.universe
diag = st.session_state.get("mapping_diag", {})

if universe.empty:
    st.error("F&O universe nahi bana. Equity aur F&O CSV mapping check karo.")
    st.json(diag)
    st.stop()

capital, auto_refresh = render_sidebar(universe)
render_scanner_and_search(token, universe, instruments.get("fno"), capital, auto_refresh)
