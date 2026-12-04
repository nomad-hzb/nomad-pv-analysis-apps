"""Everything that writes to NOMAD (entry edits, raw-file uploads) and raw-file downloads.
Part of api_calls, which re-exports all of it: import from hysprint_utils.api_calls."""

import time
from urllib.parse import quote

from hysprint_utils.api_session import REQUEST_TIMEOUT, SESSION, WRITE_SESSION


def edit_entry(url, token, entry_id, changes):
    """Patch fields on an existing entry's archive via NOMAD's own ELN-edit endpoint.

    changes: list of {"path": <dotted path into the archive, e.g.
    "data.results.0.T80">, "new_value": <value>, "action": "upsert"}
    ("action" defaults to "upsert" server-side if omitted).

    Raises requests.HTTPError on failure (400/403/404/422) - the response body
    carries NOMAD's own detail/validation-error text, which callers should
    surface as-is rather than replacing with a generic message.
    """
    response = WRITE_SESSION.post(
        f"{url}/entries/{entry_id}/edit",
        headers={"Authorization": f"Bearer {token}"},
        json={"changes": changes},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def upload_raw_file_and_wait(
    url,
    token,
    upload_id,
    filename,
    content,
    mime_type,
    poll_interval=2.0,
    max_wait=900.0,
    on_poll=None,
):
    """PUT one file (bytes) into an upload's raw folder and wait until NOMAD has processed it.

    Raises requests.HTTPError when the PUT fails, RuntimeError when NOMAD reports the
    processing as failed (with its message) and TimeoutError after max_wait seconds. The PUT
    already starts processing on this NOMAD version; the one explicit process request after it
    is tolerated to fail, the poll decides the outcome. on_poll(waited, max_wait), if given,
    is called after each poll (for a progress bar)."""
    headers = {"Authorization": f"Bearer {token}"}
    put_response = WRITE_SESSION.put(
        f"{url}/uploads/{upload_id}/raw/",
        data={"wait_for_processing": False},
        headers=headers,
        files={"file": (filename, content, mime_type)},
        timeout=REQUEST_TIMEOUT,
    )
    put_response.raise_for_status()
    WRITE_SESSION.post(
        f"{url}/uploads/{upload_id}/action/process", headers=headers, timeout=REQUEST_TIMEOUT
    )

    waited = 0.0
    while waited < max_wait:
        time.sleep(poll_interval)
        waited += poll_interval
        response = SESSION.get(
            f"{url}/uploads/{upload_id}", headers=headers, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        upload = response.json()["data"]
        if on_poll is not None:
            on_poll(waited, max_wait)
        if not upload["process_running"]:
            if upload.get("process_status") == "FAILURE":
                detail = upload.get("last_status_message") or "no message from NOMAD"
                raise RuntimeError(f"NOMAD could not process {filename}: {detail}")
            return
    raise TimeoutError(f"processing of {filename} did not finish within {int(max_wait)} s")


def download_raw_file(url, token, upload_id, path):
    """Bytes of one raw file of an upload. `path` is relative to the upload's raw folder, as
    NOMAD stores it in file references such as an SEM entry's data.detector_data. Raises
    requests.HTTPError when the file cannot be fetched."""
    response = SESSION.get(
        f"{url}/uploads/{upload_id}/raw/{quote(path, safe='/')}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response.content
