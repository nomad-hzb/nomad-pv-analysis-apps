from hysprint_utils.api_calls import _index_linked_data_by_sample, get_all_measurements_except_JV


def _linked(entry_id, sample_lab_ids, entry_type="HySprint_Annealing", extra_data=None):
    data = {"samples": [{"lab_id": lab_id} for lab_id in sample_lab_ids]}
    if extra_data:
        data.update(extra_data)
    return {
        "archive": {
            "data": data,
            "metadata": {"entry_id": entry_id, "entry_type": entry_type},
        }
    }


def test_index_linked_data_by_sample_single_sample_entry():
    linked_data = [_linked("e1", ["S1"])]
    res = _index_linked_data_by_sample(linked_data)
    assert list(res.keys()) == ["S1"]
    assert len(res["S1"]) == 1


def test_index_linked_data_by_sample_fans_out_to_every_referenced_sample():
    """Regression test for the samples[0]-only bug (issue #32): a single entry
    referencing multiple samples (e.g. several substrates annealed together in
    one oven run) must be indexed under every one of those samples, not just
    the first one listed."""
    linked_data = [_linked("e1", ["S1", "S2", "S3"])]
    res = _index_linked_data_by_sample(linked_data)
    assert set(res.keys()) == {"S1", "S2", "S3"}
    for lab_id in ("S1", "S2", "S3"):
        assert res[lab_id][0][0]["samples"][0]["lab_id"] == "S1"


def test_index_linked_data_by_sample_accumulates_multiple_entries_per_sample():
    linked_data = [_linked("e1", ["S1"]), _linked("e2", ["S1", "S2"])]
    res = _index_linked_data_by_sample(linked_data)
    assert len(res["S1"]) == 2
    assert len(res["S2"]) == 1


def test_index_linked_data_by_sample_skips_entries_with_no_samples():
    linked_data = [_linked("e1", [])]
    res = _index_linked_data_by_sample(linked_data)
    assert res == {}


def test_get_all_measurements_except_jv_fans_out_and_excludes_jv(monkeypatch):
    entries_response = {"data": [{"entry_id": "sample_entry"}]}
    archive_response = {
        "data": [
            _linked("anneal1", ["S1", "S2"], entry_type="HySprint_Annealing"),
            _linked("jv1", ["S1"], entry_type="HySprint_JVmeasurement"),
        ]
    }
    responses = iter([entries_response, archive_response])

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    def fake_post(*args, **kwargs):
        return _Resp(next(responses))

    monkeypatch.setattr("hysprint_utils.api_calls.SESSION.post", fake_post)

    res = get_all_measurements_except_JV("https://example.test/api/v1", "token", ["S1", "S2"])

    # The JV entry must be excluded, and the annealing entry must reach both samples.
    assert set(res.keys()) == {"S1", "S2"}
    assert len(res["S1"]) == 1
    assert len(res["S2"]) == 1


# --- pagination, status checks and timeouts (S2) -------------------------------------------


class _PagedServer:
    """Fake NOMAD query endpoint: serves `rows` in pages and records every request."""

    def __init__(self, rows, page_size=2):
        self.rows, self.page_size, self.requests = rows, page_size, []

    def post(self, url, headers=None, json=None, timeout=None):
        self.requests.append({"url": url, "json": json, "timeout": timeout})
        start = int((json["pagination"].get("page_after_value")) or 0)
        page = self.rows[start : start + self.page_size]
        nxt = start + self.page_size
        payload = {"data": page, "pagination": {}}
        if nxt < len(self.rows):
            payload["pagination"]["next_page_after_value"] = str(nxt)

        class _Resp:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return _Resp()


def test_query_all_follows_every_page(monkeypatch):
    from hysprint_utils import api_calls

    server = _PagedServer([{"i": n} for n in range(5)])
    monkeypatch.setattr(api_calls.SESSION, "post", server.post)
    query = {"query": {"x": 1}}
    data = api_calls.query_all("https://e.test/api", "tok", "entries/query", query)
    assert [d["i"] for d in data] == [0, 1, 2, 3, 4]
    assert len(server.requests) == 3
    assert query == {"query": {"x": 1}}  # caller's query untouched


def test_query_all_sets_default_page_size_and_timeout(monkeypatch):
    from hysprint_utils import api_calls

    server = _PagedServer([{"i": 1}], page_size=10)
    monkeypatch.setattr(api_calls.SESSION, "post", server.post)
    api_calls.query_all("https://e.test/api", "tok", "entries/query", {"query": {}})
    sent = server.requests[0]
    assert sent["json"]["pagination"]["page_size"] == api_calls.DEFAULT_PAGE_SIZE
    assert sent["timeout"] == api_calls.REQUEST_TIMEOUT


def test_query_all_stops_on_repeated_cursor(monkeypatch):
    from hysprint_utils import api_calls

    class _Loop:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"i": 1}], "pagination": {"next_page_after_value": "same"}}

    monkeypatch.setattr(api_calls.SESSION, "post", lambda *a, **k: _Loop())
    data = api_calls.query_all("https://e.test/api", "tok", "entries/query", {"query": {}})
    assert len(data) == 2  # first page, then the repeated cursor is served once and stopped


def test_get_all_mppt_returns_entries_beyond_the_first_page(monkeypatch):
    from hysprint_utils import api_calls

    sample_entries = [{"entry_id": f"e{n}"} for n in range(3)]
    archive = [
        _linked(f"m{n}", [f"S{n}"], entry_type="HySprint_MPPTrackingMeasurement") for n in range(5)
    ]
    responses = {
        "entries/query": _PagedServer(sample_entries),
        "entries/archive/query": _PagedServer(archive),
    }

    def post(url, **kwargs):
        endpoint = "entries/archive/query" if url.endswith("archive/query") else "entries/query"
        return responses[endpoint].post(url, **kwargs)

    monkeypatch.setattr(api_calls.SESSION, "post", post)
    res = api_calls.get_all_mppt("https://e.test/api", "tok", ["S0"])
    assert set(res) == {f"S{n}" for n in range(5)}


def test_get_all_batches_wth_data_raises_on_http_error(monkeypatch):
    import pytest
    import requests

    from hysprint_utils import api_calls

    class _Bad:
        def raise_for_status(self):
            raise requests.HTTPError("401")

        def json(self):
            return {}

    monkeypatch.setattr(api_calls.SESSION, "post", lambda *a, **k: _Bad())
    with pytest.raises(requests.HTTPError):
        api_calls.get_all_batches_wth_data("https://e.test/api", "tok", "T")


def test_get_all_batches_wth_data_reads_uploads_from_the_metadata_endpoint(monkeypatch):
    """The archive endpoint failed (HTTPError) for JV entries; step 1 now uses entries/query,
    and both steps read every page."""
    from hysprint_utils import api_calls

    measurements = [{"upload_id": f"U{n % 3}"} for n in range(7)] + [{"entry_id": "no upload"}]
    batches = [{"archive": {"data": {"lab_id": f"B{n}"}}} for n in range(3)]
    responses = {
        "entries/query": _PagedServer(measurements),
        "entries/archive/query": _PagedServer(batches),
    }
    endpoints = []

    def post(url, **kwargs):
        endpoint = "entries/archive/query" if url.endswith("archive/query") else "entries/query"
        endpoints.append((endpoint, kwargs["json"]["query"]))
        return responses[endpoint].post(url, **kwargs)

    monkeypatch.setattr(api_calls.SESSION, "post", post)
    res = api_calls.get_all_batches_wth_data("https://e.test/api", "tok", "HySprint_JVmeasurement")
    assert sorted(res) == ["B0", "B1", "B2"]
    assert endpoints[0] == ("entries/query", {"entry_type": "HySprint_JVmeasurement"})
    batch_query = next(q for e, q in endpoints if e == "entries/archive/query")
    assert sorted(batch_query["upload_id:any"]) == ["U0", "U1", "U2"]


def test_get_all_batches_wth_data_without_uploads_asks_nothing_more(monkeypatch):
    from hysprint_utils import api_calls

    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return _PagedServer([]).post(url, **kwargs)

    monkeypatch.setattr(api_calls.SESSION, "post", post)
    assert api_calls.get_all_batches_wth_data("https://e.test/api", "tok", "T") == []
    assert len(calls) == 1


def test_get_ids_in_batch_warns_instead_of_asserting(monkeypatch, caplog):
    from hysprint_utils import api_calls

    batch = {"archive": {"data": {"entities": [{"lab_id": "S1"}]}}}
    server = _PagedServer([batch], page_size=10)
    monkeypatch.setattr(api_calls.SESSION, "post", server.post)
    with caplog.at_level("WARNING"):
        ids = api_calls.get_ids_in_batch("https://e.test/api", "tok", ["B1", "B2"])
    assert ids == ["S1"]
    assert "asked for 2 batches" in caplog.text


def test_get_ids_per_batch_groups_skips_bad_items_and_merges_duplicates(monkeypatch, caplog):
    from hysprint_utils import api_calls

    entries = [
        {"archive": {"data": {"lab_id": "B1", "entities": [{"lab_id": "S1"}, {"name": "x"}]}}},
        {"archive": {"data": {"lab_id": "B2", "entities": [{"lab_id": "S2"}, {"lab_id": "S1"}]}}},
        {"archive": {"data": {"lab_id": "B2", "entities": [{"lab_id": "S3"}]}}},
    ]
    monkeypatch.setattr(api_calls.SESSION, "post", _PagedServer(entries, page_size=2).post)
    with caplog.at_level("WARNING"):
        per_batch = api_calls.get_ids_per_batch("https://e.test/api", "tok", ["B1", "B2", "B3"])
        flat = api_calls.get_ids_in_batch("https://e.test/api", "tok", ["B1", "B2"])
    assert per_batch == {"B1": ["S1"], "B2": ["S2", "S1", "S3"]}
    assert flat == ["S1", "S2", "S3"]  # each sample once
    assert "without a lab_id" in caplog.text
    assert "B2" in caplog.text and "B3" in caplog.text  # duplicate name, missing batch


def test_get_all_of_type_and_its_old_names_query_the_same_way(monkeypatch):
    from hysprint_utils import api_calls

    seen = []
    monkeypatch.setattr(
        api_calls,
        "get_linked_entries",
        lambda url, token, ids, query, **kw: seen.append(query["entry_type"]) or [],
    )
    api_calls.get_all_of_type("u", "t", ["S1"], "HySprint_trPL")
    api_calls.get_all_eqe("u", "t", ["S1"], "HySprint_EQE")
    api_calls.get_all_JV("u", "t", ["S1"], "HySprint_JV")
    assert seen == ["HySprint_trPL", "HySprint_EQE", "HySprint_JV"]


# =============================================================================
# get_samples_with_substrates (Excel_creator's Prefill from NOMAD)
# =============================================================================


def _ref(entry_id, upload_id="u1"):
    return f"../uploads/{upload_id}/archive/{entry_id}#/data"


def _fake_query_all(responses, queries):
    """query_all stand-in answering each call with the next response list."""
    answers = iter(responses)

    def fake(url, token, endpoint, query):
        queries.append((endpoint, query))
        return next(answers)

    return fake


def test_entry_id_from_reference():
    from hysprint_utils import api_calls

    assert api_calls.entry_id_from_reference(_ref("abc")) == "abc"
    assert api_calls.entry_id_from_reference("../upload/archive/xyz#data") == "xyz"
    for not_a_reference in (None, "", "plain text", {"m_def": "x"}, 5):
        assert api_calls.entry_id_from_reference(not_a_reference) is None


def test_get_samples_with_substrates_pairs_each_sample_with_its_substrate(monkeypatch):
    from hysprint_utils import api_calls

    samples = [
        {"archive": {"data": {"lab_id": "S1", "substrate": _ref("sub1")}}},
        {"archive": {"data": {"lab_id": "S2", "substrate": _ref("sub1")}}},
        {"archive": {"data": {"lab_id": "S3", "substrate": _ref("sub2", "other_upload")}}},
        {"archive": {"data": {"lab_id": "S4"}}},
        {"archive": {"data": {"lab_id": "S5", "substrate": _ref("gone")}}},
    ]
    substrates = [
        {"entry_id": "sub1", "archive": {"data": {"substrate": "Glass"}}},
        {"entry_id": "sub2", "archive": {"data": {"substrate": "FTO"}}},
    ]
    queries = []
    monkeypatch.setattr(api_calls, "query_all", _fake_query_all([samples, substrates], queries))
    result = api_calls.get_samples_with_substrates("https://e.test/api", "tok", "up1")

    assert [(r["sample"]["lab_id"], r["substrate"]) for r in result] == [
        ("S1", {"substrate": "Glass"}),
        ("S2", {"substrate": "Glass"}),
        ("S3", {"substrate": "FTO"}),
        ("S4", {}),
        ("S5", {}),  # referenced substrate not found
    ]
    (_, sample_query), (_, substrate_query) = queries
    assert sample_query["query"] == {"upload_id": "up1", "entry_type": "HySprint_Sample"}
    assert sample_query["required"] == {"data": "*"}
    # one query for all substrates, each id once, whatever upload they are in
    assert substrate_query["query"] == {"entry_id:any": ["gone", "sub1", "sub2"]}


def test_get_samples_with_substrates_skips_the_second_query_without_references(monkeypatch):
    from hysprint_utils import api_calls

    queries = []
    samples = [{"archive": {"data": {"lab_id": "S1"}}}, {"archive": None}]
    monkeypatch.setattr(api_calls, "query_all", _fake_query_all([samples], queries))
    result = api_calls.get_samples_with_substrates("https://e.test/api", "tok", "up1")
    assert result == [
        {"sample": {"lab_id": "S1"}, "substrate": {}},
        {"sample": {}, "substrate": {}},
    ]
    assert len(queries) == 1


def test_get_samples_with_substrates_follows_entry_types(monkeypatch):
    from hysprint_utils import api_calls

    queries = []
    monkeypatch.setattr(api_calls, "query_all", _fake_query_all([[]], queries))
    api_calls.get_samples_with_substrates("u", "t", "up1", sample_type="Other_Sample")
    assert queries[0][1]["query"]["entry_type"] == "Other_Sample"


class _FakeResponse:
    def __init__(self, status=200, content=b""):
        self.status_code = status
        self.content = content

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} error")


def test_download_raw_file_quotes_path_and_returns_bytes(monkeypatch):
    from hysprint_utils import api_calls

    calls = []

    def fake_get(url, headers, timeout):
        calls.append((url, headers, timeout))
        return _FakeResponse(content=b"tiff-bytes")

    monkeypatch.setattr(api_calls.SESSION, "get", fake_get)
    data = api_calls.download_raw_file("https://e.test/api", "tok", "UP1", "sem data/VP 1.tif")
    assert data == b"tiff-bytes"
    url, headers, timeout = calls[0]
    assert url == "https://e.test/api/uploads/UP1/raw/sem%20data/VP%201.tif"
    assert headers == {"Authorization": "Bearer tok"}
    assert timeout == api_calls.REQUEST_TIMEOUT


def test_download_raw_file_raises_on_http_error(monkeypatch):
    import pytest
    import requests

    from hysprint_utils import api_calls

    monkeypatch.setattr(api_calls.SESSION, "get", lambda *a, **k: _FakeResponse(status=404))
    with pytest.raises(requests.HTTPError):
        api_calls.download_raw_file("https://e.test/api", "tok", "UP1", "missing.tif")


def test_entry_types_include_sem():
    from hysprint_utils.config import ENTRY_TYPES

    assert ENTRY_TYPES["sem"] == "HySprint_SEM"


def test_old_private_name_still_points_to_query_all():
    from hysprint_utils import api_calls

    assert api_calls._query_all is api_calls.query_all


def test_get_all_batches_wth_data_asks_only_for_ids_in_upload_chunks(monkeypatch):
    """JV failed with an HTTP error: the lookup asks only for upload_id and the batch lab_id,
    a chunk of uploads per batch query, and skips a batch entry without lab_id."""
    from hysprint_utils import api_calls

    queries = []

    def fake_query_all(url, token, endpoint, query, timeout=None):
        queries.append((endpoint, query))
        if endpoint == "entries/query":
            return [{"upload_id": f"U{n}"} for n in range(5)]
        uploads = query["query"]["upload_id:any"]
        return [{"archive": {"data": {"lab_id": f"B_{u}"}}} for u in uploads] + [
            {"archive": {"data": {}}}
        ]

    monkeypatch.setattr(api_calls, "query_all", fake_query_all)
    monkeypatch.setattr(api_calls, "BATCH_LOOKUP_UPLOAD_CHUNK", 2)
    res = api_calls.get_all_batches_wth_data("u", "t", "HySprint_JVmeasurement")
    assert sorted(res) == [f"B_U{n}" for n in range(5)]
    assert queries[0][1]["required"] == {"include": ["upload_id"]}
    batch_queries = [q for e, q in queries if e == "entries/archive/query"]
    assert [q["query"]["upload_id:any"] for q in batch_queries] == [
        ["U0", "U1"],
        ["U2", "U3"],
        ["U4"],
    ]
    assert all(q["required"] == {"data": {"lab_id": "*"}} for q in batch_queries)


def _recording_query_all(monkeypatch, answers):
    """Replace api_calls.query_all; returns the (endpoint, query) list it was called with."""
    from hysprint_utils import api_calls

    calls = []

    def fake(url, token, endpoint, query, timeout=None):
        calls.append((endpoint, query))
        return answers[len(calls) - 1]

    monkeypatch.setattr(api_calls, "query_all", fake)
    return calls


def test_linked_entries_asks_only_for_entry_ids_then_the_linked_archives(monkeypatch):
    from hysprint_utils import api_calls

    archive = {"archive": {"data": {"samples": [{"lab_id": "S1"}]}, "metadata": {}}}
    calls = _recording_query_all(monkeypatch, [[{"entry_id": "e1"}, {"entry_id": "e2"}], [archive]])
    result = api_calls.get_linked_entries("u", "t", ["S1", "S2"], {"entry_type": "X"})
    assert result == [archive]
    (first_endpoint, first), (second_endpoint, second) = calls
    assert first_endpoint == "entries/query"
    assert first["required"] == {"include": ["entry_id"]}  # not the samples' full metadata
    assert first["query"] == {"results.eln.lab_ids:any": ["S1", "S2"]}
    assert second_endpoint == "entries/archive/query"
    linked = {"entry_references.target_entry_id:any": ["e1", "e2"], "entry_type": "X"}
    assert second["query"] == linked
    assert second["required"] == {"data": "*", "metadata": "*"}


def test_linked_entries_without_samples_sends_no_archive_query(monkeypatch):
    from hysprint_utils import api_calls

    calls = _recording_query_all(monkeypatch, [[]])
    assert api_calls.get_linked_entries("u", "t", [], {}) == []
    assert api_calls.get_linked_entries("u", "t", ["unknown"], {}) == []
    assert [endpoint for endpoint, _ in calls] == ["entries/query"]


def test_mppt_archives_keep_small_pages_and_processes_ask_only_for_data(monkeypatch):
    from hysprint_utils import api_calls

    calls = _recording_query_all(monkeypatch, [[{"entry_id": "e"}], [], [{"entry_id": "e"}], []])
    api_calls.get_all_mppt("u", "t", ["S1"])
    api_calls.get_processing_steps("u", "t", ["S1"])
    assert calls[1][1]["pagination"]["page_size"] == api_calls.MPPT_ARCHIVE_PAGE_SIZE == 100
    assert calls[3][1]["required"] == {"data": "*"}


def _retry_of(session):
    """The urllib3 Retry of the adapter that serves an https URL."""
    return session.get_adapter("https://nomad.example/api/v1").max_retries


def test_read_session_retries_transient_errors_on_get_and_post_only():
    from hysprint_utils import api_calls

    retry = _retry_of(api_calls.SESSION)
    assert set(retry.status_forcelist) == {502, 503, 504}
    assert {"GET", "POST"} <= set(retry.allowed_methods)
    assert "PUT" not in retry.allowed_methods
    assert retry.read == 0  # a 300 s read timeout is never repeated
    assert retry.total == 3 and not retry.raise_on_status  # last answer reaches raise_for_status


def test_write_session_never_resends_a_request():
    from hysprint_utils import api_calls

    retry = _retry_of(api_calls.WRITE_SESSION)
    assert retry.total == 0 or not retry.status_forcelist


def test_logins_and_lookups_share_the_read_session():
    from hysprint_utils import access_token, api_calls, auth_manager

    assert access_token.prompt_login is api_calls.prompt_login  # whose login uses SESSION
    assert auth_manager.get_current_user is api_calls.get_current_user  # on SESSION


class _UsersResponse:
    def __init__(self, data, failed):
        self._data, self._failed = data, failed

    def raise_for_status(self):
        if self._failed:
            import requests

            raise requests.HTTPError("500 error")

    def json(self):
        return {"data": self._data}


class _UsersServer:
    """Fake /users: answers every requested id it knows; ids in `broken` fail the request."""

    def __init__(self, known, broken=()):
        self.known, self.broken, self.calls = known, set(broken), []

    def get(self, url, params=None, **kwargs):
        ids = list(params["user_id"])
        self.calls.append(ids)
        data = [{"user_id": i, "name": self.known[i]} for i in ids if i in self.known]
        return _UsersResponse(data, failed=bool(self.broken & set(ids)))


def test_user_names_are_looked_up_in_chunks_not_one_request_each(monkeypatch):
    from hysprint_utils import api_calls

    known = {f"u{i}": f"Name {i}" for i in range(120)}
    server = _UsersServer(known)
    monkeypatch.setattr(api_calls.SESSION, "get", server.get)
    names = api_calls._resolve_user_names("https://e.test/api/v1", "tok", list(known) + ["gone"])
    assert names == known  # an unknown id is just left out
    assert [len(c) for c in server.calls] == [50, 50, 21]


def test_a_failing_chunk_falls_back_to_one_request_per_id(monkeypatch):
    from hysprint_utils import api_calls

    server = _UsersServer({"a": "A", "b": "B", "bad": "X"}, broken={"bad"})
    monkeypatch.setattr(api_calls.SESSION, "get", server.get)
    names = api_calls._resolve_user_names("https://e.test/api/v1", "tok", ["a", "bad", "b"])
    assert names == {"a": "A", "b": "B"}
    assert server.calls == [["a", "bad", "b"], ["a"], ["bad"], ["b"]]


def test_sample_entry_links_only_for_the_requested_samples(monkeypatch):
    from hysprint_utils import api_calls

    entries = [
        {"entry_id": "e1", "upload_id": "u1", "results": {"eln": {"lab_ids": ["S1", "other"]}}},
        {"entry_id": "e2", "upload_id": "u2", "results": {"eln": {"lab_ids": ["S2"]}}},
    ]
    monkeypatch.setattr(api_calls, "query_all", lambda *a, **k: entries)
    links = api_calls.get_sample_entry_links("https://o.test/nomad-oasis/api/v1", "t", ["S1", "S2"])
    assert set(links) == {"S1", "S2"}
    assert links["S2"].endswith("/upload/id/u2/entry/id/e2")


class _MeResponse:
    def __init__(self, status, data=None):
        self.status_code = status
        self._data = data if data is not None else {"detail": "Not authenticated"}
        self.text = str(self._data)

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} error", response=self)

    def json(self):
        return self._data


def test_get_current_user_asks_users_me_with_the_token(monkeypatch):
    from hysprint_utils import api_calls

    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers))
        return _MeResponse(200, {"name": "Ada"})

    monkeypatch.setattr(api_calls.SESSION, "get", fake_get)
    assert api_calls.get_current_user("https://e.test/api/v1", "tok") == {"name": "Ada"}
    assert calls == [("https://e.test/api/v1/users/me", {"Authorization": "Bearer tok"})]


def test_verify_token_uses_the_shared_check_and_reports_a_refusal(monkeypatch):
    import requests

    from hysprint_utils import api_calls, auth_manager

    manager = auth_manager.AuthenticationManager("https://e.test", "/api/v1")
    manager.current_token = "tok"
    monkeypatch.setattr(api_calls.SESSION, "get", lambda *a, **k: _MeResponse(200, {"name": "Ada"}))
    assert manager.verify_token() == {"name": "Ada"}
    assert manager.get_user_display_name() == "Ada"

    monkeypatch.setattr(api_calls.SESSION, "get", lambda *a, **k: _MeResponse(401))
    try:
        manager.verify_token()
    except requests.HTTPError:
        pass
    else:
        raise AssertionError("a refused token must raise")


# --- NOMAD groups (#347) --------------------------------------------------------------------


class _Json:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_get_user_groups_asks_for_the_current_users_groups_sorted_by_name(monkeypatch):
    from hysprint_utils import api_calls

    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append((url, params, timeout))
        if url.endswith("/users/me"):
            return _Json({"user_id": "me-1"})
        return _Json(
            {
                "pagination": {"total": 3},
                "data": [
                    {"group_id": "g2", "group_name": "SE-APET Ulteon"},
                    {"group_id": "g1", "group_name": "hzb se-alm"},
                    {"group_name": "no id"},
                ],
            }
        )

    monkeypatch.setattr(api_calls.SESSION, "get", get)
    groups = api_calls.get_user_groups("https://e.test/api", "tok")
    assert groups == [
        {"group_id": "g1", "group_name": "hzb se-alm"},
        {"group_id": "g2", "group_name": "SE-APET Ulteon"},
    ]
    assert calls[1][0] == "https://e.test/api/groups"
    assert calls[1][1]["user_id"] == "me-1"
    assert calls[1][2] is not None  # every request has a timeout


def test_get_batch_ids_for_group_joins_viewer_and_writer_shares_over_pages(monkeypatch):
    from hysprint_utils import api_calls

    def lab(*ids):
        return {"entry_id": "e", "results": {"eln": {"lab_ids": list(ids)}}}

    viewer = _PagedServer([lab("B_1"), lab("B_2"), {"entry_id": "no lab id"}], page_size=2)
    writer = _PagedServer([lab("B_2"), lab("B_3")], page_size=2)
    queries = []

    def post(url, headers=None, json=None, timeout=None):
        queries.append(json["query"])
        server = viewer if "viewer_groups" in json["query"] else writer
        return server.post(url, headers=headers, json=json, timeout=timeout)

    monkeypatch.setattr(api_calls.SESSION, "post", post)
    ids = api_calls.get_batch_ids_for_group("https://e.test/api", "tok", "g2")
    assert ids == ["B_1", "B_2", "B_3"]
    assert len(viewer.requests) == 2  # second page read
    assert {"entry_type": api_calls.ENTRY_TYPES["batch"], "writer_groups": "g2"} in queries
    assert all(
        r["json"]["required"] == {"include": ["entry_id", "results.eln.lab_ids"]}
        for r in viewer.requests + writer.requests
    )
