import threading

import httpx
import pytest

from localcua.models.catalog import HOLO4_27B, Build
from localcua.models.download import (
    DownloadCancelled,
    build_files,
    delete_build,
    download_build,
    download_file,
    hf_url,
    list_downloads,
    read_registry,
)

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


def sized_server(sizes: dict[str, int]):
    """Serves a file of the listed size for each path (by URL suffix)."""

    def handler(request: httpx.Request):
        name = request.url.path.split("/resolve/main/")[1]
        blob = b"x" * sizes.get(name, 10)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(blob))})
        return httpx.Response(200, content=blob, headers={"content-length": str(len(blob))})

    return handler


def test_hf_url():
    assert hf_url("Hcompany/Holo4-27B-GGUF", "q4_k_m.gguf") == \
        "https://huggingface.co/Hcompany/Holo4-27B-GGUF/resolve/main/q4_k_m.gguf"
    assert hf_url("unsloth/Q-GGUF", "BF16/a b.gguf").endswith("/resolve/main/BF16/a%20b.gguf")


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


def gguf_build(quant, shards=1, mmproj=("Hcompany/Holo4-27B-GGUF", "mmproj.f16.gguf")):
    files = [{"path": f"{quant}-0000{i + 1}-of-0000{shards}.gguf" if shards > 1 else f"{quant}.gguf",
              "size": 100} for i in range(shards)]
    return Build(id=f"r/repo:{quant}", model_id="holo4-27b", backend="gguf", repo="r/repo", quant=quant,
                 source="test", files=files, mmproj_repo=mmproj[0], mmproj_file=mmproj[1], mmproj_size=20)


def test_download_build_with_shards_and_vision_encoder(tmp_path):
    b = gguf_build("BF16", shards=2)
    sizes = {f["path"]: f["size"] for f in b.files} | {"mmproj.f16.gguf": 20}
    progress = []
    files = download_build(tmp_path, b, lambda *a: progress.append(a),
                           client=httpx.Client(transport=httpx.MockTransport(sized_server(sizes))))
    assert files.exist() and files.mmproj.name == "mmproj.f16.gguf"
    assert files.primary == files.weights[0]
    assert progress[-1][1] == progress[-1][2] == 220  # whole-build progress
    reg = read_registry(tmp_path)
    assert reg[b.id]["complete"] is True
    [row] = list_downloads(tmp_path)
    assert row["complete"] and row["disk_gb"] == 0.0 and row["build"]["quant"] == "BF16"


def test_delete_keeps_a_vision_encoder_another_build_uses(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(sized_server({})))
    a, b = gguf_build("IQ3_M"), gguf_build("Q4_K_M")
    download_build(tmp_path, a, client=client)
    download_build(tmp_path, b, client=client)
    fa, fb = build_files(tmp_path, a), build_files(tmp_path, b)
    delete_build(tmp_path, a)
    assert not fa.weights[0].exists() and fa.mmproj.exists()  # still needed by b
    assert [r["build"]["id"] for r in list_downloads(tmp_path)] == [b.id]
    freed = delete_build(tmp_path, b)
    assert not fb.mmproj.exists() and freed >= 0
    assert list_downloads(tmp_path) == []
    assert not (tmp_path / "r__repo").exists()  # empty folders tidied


def test_partial_download_is_listed_and_deletable(tmp_path):
    b = gguf_build("Q4_K_M")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(DownloadCancelled):
        download_build(tmp_path, b, cancel=cancel, client=httpx.Client(transport=httpx.MockTransport(range_server(BLOB))))
    [row] = list_downloads(tmp_path)
    assert not row["complete"]
    delete_build(tmp_path, b)
    assert list_downloads(tmp_path) == []


def test_mlx_build_downloads_the_model_folder(tmp_path):
    b = Build(id="abenzerps/Holo4-27B-MLX:Holo4-27B-MLX-4bit", model_id=HOLO4_27B.id, backend="mlx",
              repo="abenzerps/Holo4-27B-MLX", quant="4bit", source="abenzerps MLX", subdir="Holo4-27B-MLX-4bit",
              files=[{"path": f"Holo4-27B-MLX-4bit/{n}", "size": 10}
                     for n in ("config.json", "model.safetensors", "preprocessor_config.json")])
    files = download_build(tmp_path, b, client=httpx.Client(transport=httpx.MockTransport(sized_server({}))))
    assert files.mmproj is None
    assert files.primary == tmp_path / "abenzerps__Holo4-27B-MLX" / "Holo4-27B-MLX-4bit"
    assert (files.primary / "config.json").exists() and files.exist()


def test_a_copy_you_already_have_is_linked_not_downloaded(tmp_path):
    from localcua.models.download import find_local_copy, link_local_copy

    mine = tmp_path / "my-models" / "unsloth-inkling"
    mine.mkdir(parents=True)
    (mine / "IQ3_M.gguf").write_bytes(b"w" * 100)
    (tmp_path / "my-models" / ".cache").mkdir()
    (tmp_path / "my-models" / ".cache" / "mmproj.f16.gguf").write_bytes(b"m" * 20)  # hidden: ignored
    roots = (str(tmp_path / "my-models"),)
    assert find_local_copy("IQ3_M.gguf", 99, roots) is None  # size must match exactly
    assert find_local_copy("mmproj.f16.gguf", 20, roots) is None

    b = gguf_build("IQ3_M")
    b.files[0]["size"] = 100
    files = build_files(tmp_path / "models", b)
    assert link_local_copy(files.weights[0], b.files[0]["path"], 100, roots) == mine / "IQ3_M.gguf"
    assert files.weights[0].stat().st_nlink == 2  # a hard link: no second copy on disk
    log = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: (log.append((r.method, r.url.path)), sized_server({"IQ3_M.gguf": 100})(r))[1]))
    download_build(tmp_path / "models", b, client=client)
    assert ("GET", "/r/repo/resolve/main/IQ3_M.gguf") not in log  # only the vision encoder came down

    assert delete_build(tmp_path / "models", b) == 0.0  # deleting frees nothing ...
    assert (mine / "IQ3_M.gguf").read_bytes() == b"w" * 100  # ... and your copy stays
