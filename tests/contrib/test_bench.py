"""Benchmark harness tests (#368): list parsing, scoring, the run loop and the summary.

The fetch seam is injected (``fetch_fn``), so nothing here touches the network. The list
fixture is written for these tests; no upstream entries are copied.
"""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from polyfetch_scrape._backends import FingerprintBlock
from polyfetch_scrape.contrib.bench import (
    Entry,
    app,
    is_challenge,
    parse_list,
    passed,
    run,
    safe_name,
    summarize,
)
from polyfetch_scrape.errors import FetchError
from polyfetch_scrape.render_options import RenderOptions
from polyfetch_scrape.response import Response

_LIST = """import type { Config } from "./types.js";

export const CONFIG: Config = {
  attempts: 5,
};

export const ALL_TESTS: TestConfig[] = [
  {
    name: "alpha",
    url: "https://alpha.example/item?a=1",
    antibot: "none",
    industry: "Testing",
    containsText: "Alpha \\"quoted\\" item",
  },
  {
    name: "beta/two",
    url: "https://beta.example/p/2",
    antibot: "akamai",
    containsText:
      "Beta item on a second line",
  },
  {
    name: "gamma",
    url: "https://gamma.example/",
    antibot: "aws-waf",
    containsText: `"sku":"0042"`,
  },
];
"""


def _resp(status: int = 200, body: bytes = b"", url: str = "https://alpha.example/") -> Response:
    return Response(
        url=url, status=status, headers={}, body=body, content_type="text/html", backend="httpx"
    )


# --- parse_list ---------------------------------------------------------------------------


def test_parse_list_reads_every_entry_with_its_fields() -> None:
    entries = parse_list(_LIST)

    assert [e.name for e in entries] == ["alpha", "beta/two", "gamma"]
    assert entries[0] == Entry(
        name="alpha",
        url="https://alpha.example/item?a=1",
        antibot="none",
        expected_text='Alpha "quoted" item',
    )


def test_parse_list_reads_a_value_on_the_next_line() -> None:
    assert parse_list(_LIST)[1].expected_text == "Beta item on a second line"


def test_parse_list_reads_a_backtick_string_as_plain_text() -> None:
    assert parse_list(_LIST)[2].expected_text == '"sku":"0042"'


def test_parse_list_refuses_a_template_string_with_a_placeholder() -> None:
    text = _LIST.replace('`"sku":"0042"`', "`sku ${id}`")

    with pytest.raises(ValueError, match="template"):
        parse_list(text)


def test_parse_list_refuses_an_entry_missing_a_field() -> None:
    text = _LIST.replace('    url: "https://gamma.example/",\n', "")

    with pytest.raises(ValueError, match="url"):
        parse_list(text)


def test_parse_list_allows_an_entry_without_an_antibot() -> None:
    text = _LIST.replace('    antibot: "aws-waf",\n', "")

    assert parse_list(text)[2].antibot is None


def test_parse_list_refuses_a_list_with_no_entries() -> None:
    with pytest.raises(ValueError, match="no entries"):
        parse_list("export const ALL_TESTS = [];\n")


# --- safe_name ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [("alpha", "alpha"), ("beta/two", "beta_two"), ("../etc", "_etc"), ("", "_")],
)
def test_safe_name_keeps_a_body_file_inside_the_output_dir(name: str, expected: str) -> None:
    assert safe_name(name) == expected


def test_safe_name_stays_under_the_file_name_limit() -> None:
    assert len(safe_name("x" * 300)) == 100


def test_parse_list_refuses_two_entries_sharing_a_file_name() -> None:
    text = _LIST.replace('name: "gamma"', 'name: "beta_two"')

    with pytest.raises(ValueError, match="same file name"):
        parse_list(text)


# --- passed / is_challenge ----------------------------------------------------------------


def test_passed_needs_a_2xx_the_text_ignoring_case_and_no_error() -> None:
    assert passed(200, None, b"<p>ALPHA item</p>", "alpha item") is True


@pytest.mark.parametrize(
    ("status", "error_type", "body"),
    [
        (200, None, b"<p>something else</p>"),  # text missing
        (403, None, b"<p>alpha item</p>"),  # not 2xx
        (None, "FetchError", b""),  # no response at all
        (200, "FingerprintBlock", b"<p>alpha item</p>"),  # raised, even with a 2xx excerpt
    ],
)
def test_passed_is_false_otherwise(status: int | None, error_type: str | None, body: bytes) -> None:
    assert passed(status, error_type, body, "alpha item") is False


def test_is_challenge_flags_a_structural_marker_and_a_challenge_title() -> None:
    assert is_challenge(200, b'<form action="/errors/validateCaptcha" method="get">') is True
    assert is_challenge(200, b"<html><title>Just a moment...</title></html>") is True


def test_is_challenge_ignores_a_page_that_only_mentions_captcha() -> None:
    body = b"<title>Shop</title><script src='/js/captcha-widget.js'></script>DataDome"

    assert is_challenge(200, body) is False


def test_is_challenge_reads_past_32_kib() -> None:
    body = b"<title>Shop</title>" + b"x" * 40_000 + b'<div id="sec-cpt-if"></div>'

    assert is_challenge(200, body) is True


# --- run ----------------------------------------------------------------------------------


def _entries() -> list[Entry]:
    return parse_list(_LIST)


def test_run_records_each_url_and_writes_its_body(tmp_path: Path) -> None:
    def fake_fetch(url: str) -> Response:
        if url == "https://alpha.example/item?a=1":
            return _resp(body=b'Alpha "QUOTED" item', url=url)
        if url == "https://beta.example/p/2":
            raise FingerprintBlock("blocked", status=403, body_excerpt="<p>no</p>")
        raise FetchError("connect failed")

    records = run(_entries(), fake_fetch, tmp_path, workers=2)

    by_name = {r["name"]: r for r in records}
    assert [r["name"] for r in records] == ["alpha", "beta/two", "gamma"]
    assert by_name["alpha"]["passed"] is True
    assert by_name["alpha"]["backend"] == "httpx"
    assert by_name["alpha"]["final_url"] == "https://alpha.example/item?a=1"
    assert by_name["beta/two"]["passed"] is False
    assert by_name["beta/two"]["error_type"] == "FingerprintBlock"
    assert by_name["beta/two"]["status"] == 403
    assert by_name["gamma"]["status"] is None
    assert by_name["gamma"]["error"] == "connect failed"
    assert (tmp_path / "bodies" / "alpha.bin").read_bytes() == b'Alpha "QUOTED" item'
    assert (tmp_path / "bodies" / "beta_two.bin").read_bytes() == b"<p>no</p>"


def test_run_redacts_the_proxy_from_an_error(tmp_path: Path) -> None:
    def fake_fetch(url: str) -> Response:
        raise FetchError("connect to proxy.example:8080 refused")

    records = run(_entries(), fake_fetch, tmp_path, workers=1, redact=("proxy.example",))

    assert records[0]["error"] == "connect to <proxy>:8080 refused"


def test_run_records_an_unexpected_error_instead_of_losing_the_run(tmp_path: Path) -> None:
    def fake_fetch(url: str) -> Response:
        if url == "https://gamma.example/":
            raise RuntimeError("backend bug")
        return _resp(body=b"nothing", url=url)

    records = run(_entries(), fake_fetch, tmp_path, workers=1)

    assert records[2]["error_type"] == "RuntimeError"
    assert records[2]["passed"] is False
    assert records[0]["status"] == 200


# --- summarize ----------------------------------------------------------------------------


def _write_run(
    path: Path, passes: dict[str, bool], mode: str = "headless", list_sha256: str = "aa"
) -> Path:
    path.mkdir()
    records = [{"name": n, "passed": p} for n, p in passes.items()]
    meta = {"mode": mode, "list_sha256": list_sha256}
    (path / "results.json").write_text(json.dumps({"meta": meta, "results": records}))
    return path


def test_summarize_counts_scores_pass_counts_and_flips(tmp_path: Path) -> None:
    a = _write_run(tmp_path / "a", {"s1": True, "s2": True, "s3": False, "s4": False})
    b = _write_run(tmp_path / "b", {"s1": True, "s2": False, "s3": False, "s4": True}, "headed")
    c = _write_run(tmp_path / "c", {"s1": True, "s2": True, "s3": False, "s4": False})

    summary = summarize([a, b, c])

    assert summary["runs"] == [
        {"run": str(a), "mode": "headless", "score": 2, "gained": [], "lost": []},
        {"run": str(b), "mode": "headed", "score": 2, "gained": ["s4"], "lost": ["s2"]},
        {"run": str(c), "mode": "headless", "score": 2, "gained": [], "lost": []},
    ]
    assert summary["sites_by_pass_count"] == {"0": 1, "1": 1, "2": 1, "3": 1}
    assert summary["majority_passes"] == 2


def test_summarize_refuses_runs_over_different_lists(tmp_path: Path) -> None:
    a = _write_run(tmp_path / "a", {"s1": True})
    b = _write_run(tmp_path / "b", {"s2": True})

    with pytest.raises(ValueError, match="same sites"):
        summarize([a, b])


def test_summarize_refuses_runs_over_different_list_files(tmp_path: Path) -> None:
    a = _write_run(tmp_path / "a", {"s1": True}, list_sha256="aa")
    b = _write_run(tmp_path / "b", {"s1": True}, list_sha256="bb")

    with pytest.raises(ValueError, match="same list"):
        summarize([a, b])


# --- CLI ----------------------------------------------------------------------------------


def test_run_command_writes_results_with_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, object]] = []

    def fake_fetch(url: str, **kwargs: object) -> Response:
        seen.append(kwargs)
        return _resp(body=b'alpha "quoted" item beta item on a second line "sku":"0042"')

    probed: list[bool] = []

    def fake_launch_error(headless: bool = True) -> Exception | None:
        probed.append(headless)
        return None

    monkeypatch.setattr("polyfetch_scrape.contrib.bench.fetch", fake_fetch)
    monkeypatch.setattr("polyfetch_scrape.contrib.bench.chromium_launch_error", fake_launch_error)
    monkeypatch.setenv("BENCH_TEST_PROXY", "http://user:secret@proxy.example:8080")
    list_path = tmp_path / "list.ts"
    list_path.write_text(_LIST)
    out = tmp_path / "out"

    result = CliRunner().invoke(
        app,
        [
            "run",
            str(list_path),
            str(out),
            "--headed",
            "--proxy-env",
            "BENCH_TEST_PROXY",
            "--commit",
            "abc123",
            "--seed",
            "7",
        ],
    )

    assert result.exit_code == 0, result.output
    assert result.output == "headed+proxy: 3/3 passed\n"
    data = json.loads((out / "results.json").read_text())
    assert data["meta"]["mode"] == "headed+proxy"
    assert data["meta"]["commit"] == "abc123"
    assert data["meta"]["seed"] == 7
    assert data["meta"]["entries"] == 3
    assert len(data["meta"]["list_sha256"]) == 64
    assert "secret" not in (out / "results.json").read_text()
    assert {r["name"] for r in data["results"]} == {"alpha", "beta/two", "gamma"}
    assert seen[0]["proxy"] == "http://user:secret@proxy.example:8080"
    render = seen[0]["render"]
    assert isinstance(render, RenderOptions)
    assert render.headless is False
    assert probed == [False]


def _no_fetch(url: str, **kwargs: object) -> Response:
    raise AssertionError("a refused run must not fetch")


@pytest.mark.parametrize("value", [None, ""])
def test_run_command_refuses_a_proxy_env_that_is_unset_or_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    monkeypatch.setattr("polyfetch_scrape.contrib.bench.fetch", _no_fetch)
    if value is None:
        monkeypatch.delenv("BENCH_TEST_PROXY", raising=False)
    else:
        monkeypatch.setenv("BENCH_TEST_PROXY", value)
    list_path = tmp_path / "list.ts"
    list_path.write_text(_LIST)

    result = CliRunner().invoke(
        app, ["run", str(list_path), str(tmp_path / "out"), "--proxy-env", "BENCH_TEST_PROXY"]
    )

    assert result.exit_code == 2
    assert "BENCH_TEST_PROXY" in result.output
    assert not (tmp_path / "out").exists()


def test_run_command_refuses_an_output_dir_that_is_not_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("polyfetch_scrape.contrib.bench.fetch", _no_fetch)
    list_path = tmp_path / "list.ts"
    list_path.write_text(_LIST)
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").write_text("{}")

    result = CliRunner().invoke(app, ["run", str(list_path), str(out)])

    assert result.exit_code == 2
    assert "not empty" in result.output
    assert (out / "results.json").read_text() == "{}"


def test_run_command_refuses_to_start_when_chromium_does_not_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("polyfetch_scrape.contrib.bench.fetch", _no_fetch)
    monkeypatch.setattr(
        "polyfetch_scrape.contrib.bench.chromium_launch_error",
        lambda headless=True: RuntimeError("Executable doesn't exist at /x\nmore detail"),
    )
    list_path = tmp_path / "list.ts"
    list_path.write_text(_LIST)

    result = CliRunner().invoke(app, ["run", str(list_path), str(tmp_path / "out")])

    assert result.exit_code == 2
    assert "make doctor" in result.output
    assert "Executable doesn't exist" in result.output
    assert not (tmp_path / "out").exists()


def test_summary_command_prints_the_summary_as_json(tmp_path: Path) -> None:
    a = _write_run(tmp_path / "a", {"s1": True, "s2": False})

    result = CliRunner().invoke(app, ["summary", str(a)])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["majority_passes"] == 1
