"""HTTP sessions, the paged NOMAD query and the lookup errors. Part of api_calls, which
re-exports all of it: import from hysprint_utils.api_calls."""

import logging

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from hysprint_utils.north import expired_token_hint, is_expired_token

logger = logging.getLogger(__name__)

# (connect, read) seconds for every request. Archive queries of a few thousand entries are
# slow, so the read timeout is generous; it only exists so a dead server cannot hang an app.
REQUEST_TIMEOUT = (10, 300)
DEFAULT_PAGE_SIZE = 10000
# Answers of an overloaded or restarting Oasis proxy that are worth one more try.
TRANSIENT_STATUSES = (502, 503, 504)


def _make_session(retry_transient):
    """A requests.Session: one kept-alive connection per host instead of a new TLS handshake
    per request (query_all pages, one /users lookup per author, upload polls).

    With retry_transient, a 502/503/504 or a failed connect is tried again up to 3 times
    (waits of about 1, 2 and 4 s), for GET and POST. A read timeout is not retried: the read
    timeout is 300 s, so retrying it would hold an app for many minutes. After the last try
    the response is returned as it is, so raise_for_status reports it as before."""
    session = requests.Session()
    if retry_transient:
        retry = Retry(
            total=3,
            connect=3,
            read=0,
            status=3,
            backoff_factor=1.0,
            status_forcelist=TRANSIENT_STATUSES,
            allowed_methods=frozenset({"GET", "POST"}),
            raise_on_status=False,
            respect_retry_after_header=False,  # keeps the wait bounded
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
    session.hooks["response"].append(_explain_expired_token)
    return session


def _explain_expired_token(response, *args, **kwargs):
    """Response hook: an expired-token 401 raises with what to do about it on a new line.

    Every app prints a failed request as str(error); with this the user also reads how to
    get a fresh token (north.expired_token_hint) instead of only "401 Unauthorized"."""
    if not is_expired_token(response):
        return response
    raise_original = response.raise_for_status

    def raise_with_hint():
        try:
            raise_original()
        except requests.HTTPError as error:
            raise requests.HTTPError(
                f"{error}\n{expired_token_hint()}", response=error.response, request=error.request
            ) from None

    response.raise_for_status = raise_with_hint
    return response


# Reads, queries (POST to entries/query) and logins: safe to send again.
SESSION = _make_session(retry_transient=True)
# Uploads, processing requests and edits are never retried, so nothing is sent twice.
WRITE_SESSION = _make_session(retry_transient=False)


class EntryLookupError(LookupError, AssertionError):
    """NOMAD did not return the entry (or entries) a lookup needs: none, or several where
    exactly one is expected. These lookups used assert before, which python -O skips; the
    AssertionError base keeps every existing `except AssertionError` handler working."""


def _exactly_one(data, what):
    """The only item of data, or EntryLookupError naming what was looked up."""
    if len(data) != 1:
        found = "no entry" if not data else f"{len(data)} entries"
        raise EntryLookupError(f"NOMAD returned {found} for {what}, expected exactly one")
    return data[0]


# Safety stop for the page loop (a server that keeps returning a next page forever).
MAX_PAGES = 1000


def query_all(url, token, endpoint, query, timeout=REQUEST_TIMEOUT):
    """POST a NOMAD query and return the "data" of every page, in order.

    Follows pagination.next_page_after_value, so a result larger than the page size is
    returned complete instead of silently cut off. Raises requests.HTTPError on a failed
    page. The caller's query is not modified. A query without a page size gets
    DEFAULT_PAGE_SIZE.
    """
    query = {**query, "pagination": {"page_size": DEFAULT_PAGE_SIZE, **query.get("pagination", {})}}
    headers = {"Authorization": f"Bearer {token}"}
    data = []
    seen_cursors = set()
    for _ in range(MAX_PAGES):
        response = SESSION.post(f"{url}/{endpoint}", headers=headers, json=query, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        data.extend(payload["data"])
        cursor = (payload.get("pagination") or {}).get("next_page_after_value")
        if not cursor or cursor in seen_cursors:
            return data
        seen_cursors.add(cursor)
        query = {**query, "pagination": {**query["pagination"], "page_after_value": cursor}}
    logger.warning(
        "query to %s stopped after %d pages; the result may be incomplete", endpoint, MAX_PAGES
    )
    return data


# Old private name, kept so code written against it keeps working.
_query_all = query_all
