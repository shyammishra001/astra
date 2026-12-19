import io
import time

import pandas as pd
import requests

from config import BASE_URL, QUOTE_BATCH_SIZE


class ApiError(Exception):
    pass


class AuthError(ApiError):
    pass


def is_auth_error(response):
    if response is None:
        return False

    if response.status_code in (401, 403):
        return True

    if response.status_code == 400:
        text = response.text.lower()
        return (
            "authorization" in text
            or "token" in text
            or "auth" in text
        )

    return False


def get_request(
    token,
    path,
    params=None,
    timeout=45,
    retries=3,
):
    headers = {
        "Authorization": token,
        "Accept": "application/json",
    }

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

            if is_auth_error(response):
                raise AuthError(
                    "Token expire ho gaya, naya token dalo"
                )

            if response.status_code == 429:
                time.sleep(1.5 + attempt * 1.5)
                continue

            if response.status_code >= 500:
                time.sleep(1.0 + attempt)
                continue

            return response

        except AuthError:
            raise

        except requests.RequestException:
            if attempt == retries - 1:
                return None

            time.sleep(1.0 + attempt)

    return last_response


def verify_token(token):
    response = get_request(
        token=token,
        path="/user/profile",
        timeout=25,
        retries=2,
    )

    if response is None:
        return False, "Login verify nahi ho paya"

    if response.status_code != 200:
        return False, "Token galat hai ya expire ho gaya"

    return True, ""


def download_csv(token, source):
    response = get_request(
        token=token,
        path="/market/instruments",
        params={"source": source},
        timeout=90,
        retries=3,
    )

    if response is None:
        raise ApiError(
            f"{source} instruments data nahi mila"
        )

    if response.status_code != 200:
        raise ApiError(
            f"{source} instruments load nahi hue"
        )

    return pd.read_csv(io.StringIO(response.text))


def fetch_quotes(token, security_ids):
    clean_ids = []

    for security_id in security_ids:
        value = str(security_id).strip()

        if value and value not in clean_ids:
            clean_ids.append(value)

    result = {}

    for start in range(
        0,
        len(clean_ids),
        QUOTE_BATCH_SIZE,
    ):
        batch = clean_ids[
            start:start + QUOTE_BATCH_SIZE
        ]

        scrip_codes = ",".join(
            f"NSE_{security_id}"
            for security_id in batch
        )

        response = get_request(
            token=token,
            path="/market/quotes/full",
            params={"scrip-codes": scrip_codes},
            timeout=60,
            retries=3,
        )

        if response is None:
            continue

        if response.status_code != 200:
            continue

        try:
            payload = response.json()
        except Exception:
            continue

        data = payload.get("data", {})

        if not isinstance(data, dict):
            continue

        for key, value in data.items():
            if not isinstance(value, dict):
                continue

            clean_key = str(key).replace(
                "NSE_",
                "",
            ).strip()

            result[clean_key] = value

    return result


def fetch_option_chain(
    token,
    underlying_security_id,
    expiry,
    strike_count=15,
):
    response = get_request(
        token=token,
        path="/market/option-chain",
        params={
            "exchange": "NSE",
            "segment": "EQUITY",
            "underlying-scrip": str(
                underlying_security_id
            ),
            "expiry": expiry,
            "strike_count": strike_count,
        },
        timeout=45,
        retries=3,
    )

    if response is None:
        return None, {}, "Option chain data nahi mila"

    if response.status_code != 200:
        try:
            payload = response.json()
        except Exception:
            payload = {}

        message = (
            payload.get("debug_info")
            or payload.get("message")
            or payload.get("error")
            or "Option chain available nahi hai"
        )

        return None, {}, str(message)

    try:
        payload = response.json()
    except Exception:
        return None, {}, "Option chain JSON nahi mila"

    data = payload.get("data", {})

    if not isinstance(data, dict):
        return None, {}, "Option chain empty hai"

    underlying_ltp = data.get("underlying_ltp", 0)

    try:
        underlying_ltp = float(underlying_ltp or 0)
    except Exception:
        underlying_ltp = 0.0

    raw_strikes = data.get("strikes", {})

    if not isinstance(raw_strikes, dict):
        return None, {}, "Strike data nahi mila"

    strikes = {}

    for key, value in raw_strikes.items():
        try:
            strike = float(key)
        except Exception:
            continue

        if isinstance(value, dict):
            strikes[strike] = value

    if not strikes:
        return None, {}, "Option chain empty hai"

    return (
        underlying_ltp,
        dict(sorted(strikes.items())),
        "",
    )
