"""Logins: password login, token prompt and the current user. Part of api_calls, which
re-exports all of it: import from hysprint_utils.api_calls."""

import getpass

import requests

from hysprint_utils.api_session import REQUEST_TIMEOUT, SESSION


def _error_detail(response):
    """NOMAD's own reason for a refused request ("detail"), else the start of the body."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return str(detail) if detail else (response.text or "")[:200]


def password_login(url, username, password, timeout=REQUEST_TIMEOUT):
    """A NOMAD access token for username and password: the one login every module uses.

    POSTs to {url}/auth/token as form data (never in the URL, which would leak the password
    into logs). Raises requests.HTTPError with NOMAD's reason (e.g. "Invalid credentials")
    and the response attached when the login is refused, ValueError when the answer holds
    no token."""
    response = SESSION.post(
        f"{url}/auth/token",
        data={"username": username, "password": password},
        timeout=timeout,
    )
    if not response.ok:
        raise requests.HTTPError(
            f"NOMAD login failed ({response.status_code}): {_error_detail(response)}",
            response=response,
        )
    token = (response.json() or {}).get("access_token")
    if not token:
        raise ValueError("Access token not found in response.")
    return token


def get_current_user(url, token, timeout=REQUEST_TIMEOUT):
    """The NOMAD user the token belongs to ({url}/users/me), as NOMAD's JSON (name, username,
    email, user_id, ...). Raises requests.HTTPError when the token is refused (401/403) or
    the server fails, and the other requests exceptions when it cannot be reached."""
    response = SESSION.get(
        f"{url}/users/me", headers={"Authorization": f"Bearer {token}"}, timeout=timeout
    )
    response.raise_for_status()
    return response.json()


def prompt_login(url, name=None, timeout=REQUEST_TIMEOUT):
    """Ask for the username (unless name is given) and the password, then password_login."""
    user = name if name is not None else input("Username: ")
    return password_login(url, user, getpass.getpass("Password: "), timeout=timeout)


def get_token(url, name=None):
    """Interactive login (prompts for the password). Kept for old notebooks; apps get their
    token from access_token.get_token, which tries the environment and token file first."""
    return prompt_login(url, name)
