"""save_label() and ZenkraftClient.download_label() (offline)."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import zenkraft_client as zk

from conftest import API_KEY, FakeApi

PDF = b"%PDF-1.4 fake label"
B64 = base64.b64encode(PDF).decode()
LABEL_URL = "https://api.zenkraft.com/label/abc123.pdf"


def test_save_valid_base64(tmp_path: Path) -> None:
    path = zk.save_label({"label": B64}, tmp_path, "ORDER-1_1.pkg0", "PDF")
    assert path == (tmp_path / "ORDER-1_1.pkg0.pdf").resolve()
    assert path.read_bytes() == PDF
    zpl = zk.save_label(base64.b64encode(b"^XA^XZ").decode(), tmp_path, "z", "zplii")
    assert zpl.suffix == ".zpl" and zpl.read_bytes() == b"^XA^XZ"


def test_save_tolerates_mime_line_breaks(tmp_path: Path) -> None:
    wrapped = B64[:8] + "\n" + B64[8:]
    assert zk.save_label(wrapped, tmp_path, "wrapped", "PDF").read_bytes() == PDF


@pytest.mark.parametrize("data", ["not base64!!", "QUJD$", "QUJ", "====", B64 + "*"])
def test_save_invalid_base64(tmp_path: Path, data: str) -> None:
    with pytest.raises(zk.InvalidResponseError):
        zk.save_label(data, tmp_path, "x", "PDF")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("package", [{}, {"label": None}, {"label": ""}, {"label": "   "}])
def test_save_missing_label(tmp_path: Path, package: dict) -> None:
    with pytest.raises(zk.InvalidResponseError):
        zk.save_label(package, tmp_path, "x", "PDF")


def test_save_refuses_url(tmp_path: Path) -> None:
    with pytest.raises(zk.ConfigurationError, match="download_label"):
        zk.save_label({"label": LABEL_URL}, tmp_path, "x", "PDF")


@pytest.mark.parametrize("label_type", ["SVG", "", "pdf; rm -rf", "TXT"])
def test_save_unsupported_type(tmp_path: Path, label_type: str) -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.save_label(B64, tmp_path, "x", label_type)


@pytest.mark.parametrize(
    "stem", ["../evil", "..", "a/b", "/etc/passwd", "a\\b", "", "x" * 101, "a..b", "ü"]
)
def test_save_unsafe_filename(tmp_path: Path, stem: str) -> None:
    with pytest.raises(zk.ConfigurationError):
        zk.save_label(B64, tmp_path / "labels", stem, "PDF")


def test_save_refuses_overwrite(tmp_path: Path) -> None:
    zk.save_label(B64, tmp_path, "once", "PDF")
    with pytest.raises(FileExistsError):
        zk.save_label(base64.b64encode(b"other").decode(), tmp_path, "once", "PDF")
    assert (tmp_path / "once.pdf").read_bytes() == PDF


def test_save_refuses_symlink_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"keep")
    labels = tmp_path / "labels"
    labels.mkdir()
    (labels / "link.pdf").symlink_to(outside)
    with pytest.raises((zk.ConfigurationError, FileExistsError)):
        zk.save_label(B64, labels, "link", "PDF")
    assert outside.read_bytes() == b"keep"


# ------------------------------------------------------------------------------------ download


def test_download_ok_never_sends_key(make_client, api: FakeApi) -> None:
    api.on("GET", "/label/abc123.pdf", httpx.Response(200, content=PDF))
    client = make_client(api)
    assert client.download_label(LABEL_URL) == PDF
    (request,) = api.calls
    assert "zkkey" not in request.headers
    assert API_KEY not in str(request.headers)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.zenkraft.com/label/a.pdf",
        "https://evil.example/label/a.pdf",
        "https://api.zenkraft.com.evil.example/label/a.pdf",
        "https://api.zenkraft.com:8443/label/a.pdf",
        "https://user:pw@api.zenkraft.com/label/a.pdf",
        "ftp://api.zenkraft.com/a",
        "not a url",
    ],
)
def test_download_rejects_bad_urls(make_client, api: FakeApi, url: str) -> None:
    with pytest.raises(zk.ConfigurationError):
        make_client(api).download_label(url)
    assert api.calls == []


def test_download_eu_host_and_allowlist(make_client, api: FakeApi) -> None:
    api.on("GET", "/label/a.pdf", httpx.Response(200, content=PDF))
    eu = make_client(api, region="eu")
    with pytest.raises(zk.ConfigurationError):
        eu.download_label(LABEL_URL)  # US host from an EU client
    assert eu.download_label("https://api.eu.zenkraft.com/label/a.pdf") == PDF
    custom = make_client(api, label_hosts=["labels.example.com"])
    assert custom.download_label("https://labels.example.com/label/a.pdf") == PDF


def test_download_redirect_refused(make_client, api: FakeApi) -> None:
    api.on(
        "GET",
        "/label/abc123.pdf",
        httpx.Response(302, headers={"Location": "https://evil.example/"}),
    )
    with pytest.raises(zk.InvalidResponseError):
        make_client(api).download_label(LABEL_URL)
    assert len(api.calls) == 1


def test_download_oversize(make_client, api: FakeApi) -> None:
    class Big(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for _ in range(100):
                yield b"x" * 1024

    api.on("GET", "/label/abc123.pdf", lambda r: httpx.Response(200, stream=Big()))
    with pytest.raises(zk.InvalidResponseError, match="larger"):
        make_client(api).download_label(LABEL_URL, max_bytes=10 * 1024)


def test_download_error_status_and_empty(make_client, api: FakeApi) -> None:
    api.on(
        "GET",
        "/label/abc123.pdf",
        httpx.Response(404, text="gone"),
        httpx.Response(200, content=b""),
    )
    client = make_client(api)
    with pytest.raises(zk.InvalidResponseError):
        client.download_label(LABEL_URL)
    with pytest.raises(zk.InvalidResponseError):
        client.download_label(LABEL_URL)
