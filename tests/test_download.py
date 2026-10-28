import threading

import httpx
import pytest

from localcua.models.catalog import HOLO4_35B
from localcua.models.download import DownloadCancelled, download_file, download_model, files_for, hf_url

BLOB = bytes(range(256)) * 4096  # 1 MiB


def range_server(blob, fail_after=None, log=None):
    state = {"served": 0}

    def handler(request: httpx.Request):
        if log is not None:
            log.append((request.method, request.headers.get("range")))
        if request.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(blob))})
        start = 0
        rng = request.headers.get("range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
        body = blob[start:]
        if fail_after is not None and state["served"] == 0:
            state["served"] += 1
            body = body[:fail_after]

            def broken():
                yield body
                raise httpx.ReadError("connection reset")

            return httpx.Response(206 if rng else 200, content=broken())
        return httpx.Response(206 if rng else 200, content=body,
                              headers={"content-length": str(len(body))})

    return handler


def test_hf_url():
    assert hf_url("Hcompany/Holo4-27B-GGUF", "q4_k_m.gguf") == \
        "https://huggingface.co/Hcompany/Holo4-27B-GGUF/resolve/main/q4_k_m.gguf"


def test_download_resumes_after_connection_drop(tmp_path, monkeypatch):
    monkeypatch.setattr("localcua.models.download.time.sleep", lambda s: None)
    log = []
    client = httpx.Client(transport=httpx.MockTransport(range_server(BLOB, fail_after=300_000, log=log)))
    progress = []
    dest = tmp_path / "m.gguf"
    download_file("r/x", "m.gguf", dest, progress=lambda *a: progress.append(a), client=client)
    assert dest.read_bytes() == BLOB
    assert not (tmp_path / "m.gguf.part").exists()
    assert ("GET", "bytes=300000-") in log
    assert progress[-1][1] == progress[-1][2] == len(BLOB)


def test_download_skips_complete_file(tmp_path):
    log = []
    client = httpx.Client(transport=httpx.MockTransport(range_server(BLOB, log=log)))
    dest = tmp_path / "m.gguf"
    dest.write_bytes(BLOB)
    download_file("r/x", "m.gguf", dest, client=client)
    assert [m for m, _ in log] == ["HEAD"]


def test_download_cancel_keeps_partial(tmp_path):
    cancel = threading.Event()
    cancel.set()
    client = httpx.Client(transport=httpx.MockTransport(range_server(BLOB)))
    with pytest.raises(DownloadCancelled):
        download_file("r/x", "m.gguf", tmp_path / "m.gguf", cancel=cancel, client=client)
    assert not (tmp_path / "m.gguf").exists()


def test_download_model_fetches_vision_encoder_and_weights(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(range_server(b"x" * 1000)))
    variant = HOLO4_35B.variant("iq3_m")
    files = download_model(tmp_path, HOLO4_35B, variant, client=client)
    assert files == files_for(tmp_path, HOLO4_35B, variant)
    assert files.exist()
    assert files.mmproj.parent.name == "Hcompany__Holo4-35B-A3B-GGUF"
    assert files.model.name == "Holo4-35B-A3B.i1-IQ3_M.gguf"
