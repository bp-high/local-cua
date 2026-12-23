import json
from pathlib import Path

import httpx

from localcua.models.catalog import (
    HOLO4_27B,
    HOLO4_35B,
    MODELS,
    QWEN38_27B,
    Build,
    Source,
    builds_from_tree,
    fit,
    quant_bits,
    quant_label,
    recommend,
)
from localcua.models.hub import HubIndex
from localcua.models.server import build_command, mlx_command
from localcua.system import default_gpu_fraction

# A 24 GB M5 Pro: Metal may use ~2/3 of RAM by default; raising leaves 5 GB for macOS.
RAM = 24.0
DEFAULT_LIMIT = RAM * default_gpu_fraction(RAM)
RAISED = RAM - 5
GB = 10**9


def f(path, gb):
    return {"path": path, "type": "file", "size": int(gb * GB)}


UNSLOTH_TREE = [
    f("README.md", 0.0001), f(".gitattributes", 0.0001),
    f("Qwen3.8-27B-UD-Q3_K_XL.gguf", 13.15), f("Qwen3.8-27B-UD-Q4_K_XL.gguf", 17.56),
    f("Qwen3.8-27B-UD-IQ2_XXS.gguf", 7.27), f("Qwen3.8-27B-Q4_0.gguf", 16.06),
    f("BF16/Qwen3.8-27B-BF16-00001-of-00002.gguf", 49.99), f("BF16/Qwen3.8-27B-BF16-00002-of-00002.gguf", 4.67),
    f("Qwen3.8-27B-Q9-00001-of-00003.gguf", 1.0),  # incomplete split upload
    f("mmproj-BF16.gguf", 0.93), f("mmproj-F16.gguf", 0.93), f("imatrix_unsloth.gguf", 0.01),
    f("MTP/mtp-Qwen3.8-27B-Q4_0.gguf", 1.37), {"path": "BF16", "type": "directory"},
]
I1_TREE = [f("Holo4-27B.i1-IQ3_M.gguf", 12.58), f("Holo4-27B.i1-Q4_K_M.gguf", 16.55), f("Holo4-27B.imatrix.gguf", 0.01)]
MLX_ROOT_TREE = [f("config.json", 0.00001), f("model-00001-of-00002.safetensors", 8.0),
                 f("model-00002-of-00002.safetensors", 8.05), f("preprocessor_config.json", 0.00001),
                 f("tokenizer.json", 0.02), f("README.md", 0.00001), f("chat_template.jinja", 0.00001)]
MLX_SUBDIR_TREE = (
    [f("Holo4-27B-MLX-4bit/" + x["path"], x["size"] / GB) for x in MLX_ROOT_TREE]
    + [f("Holo4-27B-MLX-text/config.json", 0.0), f("Holo4-27B-MLX-text/model.safetensors", 14.0)]
)


def test_gguf_builds_from_a_repo_listing():
    src = Source("unsloth/Qwen3.8-27B-GGUF", "gguf", "unsloth")
    builds = {b.quant: b for b in builds_from_tree(QWEN38_27B, src, UNSLOTH_TREE)}
    assert set(builds) == {"UD-Q3_K_XL", "UD-Q4_K_XL", "UD-IQ2_XXS", "Q4_0", "BF16"}
    bf16 = builds["BF16"]
    assert [x["path"] for x in bf16.files] == ["BF16/Qwen3.8-27B-BF16-00001-of-00002.gguf",
                                               "BF16/Qwen3.8-27B-BF16-00002-of-00002.gguf"]
    assert bf16.size_gb == 54.66
    q = builds["UD-Q4_K_XL"]
    assert (q.mmproj_repo, q.mmproj_file) == ("unsloth/Qwen3.8-27B-GGUF", "mmproj-F16.gguf")  # F16 preferred
    assert q.id == "unsloth/Qwen3.8-27B-GGUF:Qwen3.8-27B-UD-Q4_K_XL.gguf"
    assert q.required_gb == round(17.56 + 0.93 + 1.5, 2)
    assert q.quality == "great" and builds["UD-IQ2_XXS"].quality == "low"


def test_repo_without_vision_encoder_uses_the_models_default():
    src = Source("mradermacher/Holo4-27B-i1-GGUF", "gguf", "mradermacher imatrix")
    builds = builds_from_tree(HOLO4_27B, src, I1_TREE)
    assert {b.quant for b in builds} == {"IQ3_M", "Q4_K_M"}
    assert all((b.mmproj_repo, b.mmproj_file) == ("Hcompany/Holo4-27B-GGUF", "mmproj.f16.gguf") for b in builds)


def test_mlx_builds_need_vision_files():
    root = builds_from_tree(QWEN38_27B, Source("mlx-community/Qwen3.8-27B-4bit", "mlx", "mlx-community"),
                            MLX_ROOT_TREE)
    assert len(root) == 1 and root[0].quant == "4bit" and root[0].subdir == ""
    assert "README.md" not in {x["path"] for x in root[0].files}
    assert root[0].required_gb == round(root[0].size_gb + 2.0, 2)
    sub = builds_from_tree(HOLO4_27B, Source("abenzerps/Holo4-27B-MLX", "mlx", "abenzerps MLX"), MLX_SUBDIR_TREE)
    assert [(b.subdir, b.quant) for b in sub] == [("Holo4-27B-MLX-4bit", "4bit")]  # text-only folder skipped


def test_quant_labels_and_bits():
    assert quant_label("q4_k_m.gguf") == "Q4_K_M"
    assert quant_label("Holo4-35B-A3B.i1-IQ3_XXS.gguf") == "IQ3_XXS"
    assert quant_label("Hcompany_Holo4-35B-A3B-Q6_K_L.gguf") == "Q6_K_L"
    assert quant_label("Qwen3.8-27B-UD-Q8_K_XL.gguf") == "UD-Q8_K_XL"
    assert [quant_bits(q) for q in ("UD-IQ1_M", "Q4_K_M", "4bit", "mxfp4", "BF16", "IQ3_XXS")] == \
        [1, 4, 4, 4, 16, 3]


def test_fit_and_recommend_on_a_24gb_mac():
    builds = list(QWEN38_27B.fallback)
    rec = recommend(builds, DEFAULT_LIMIT, RAISED, "gguf")
    assert rec.quant == "UD-Q4_K_S" and rec.required_gb <= RAISED - 0.5  # Q4_K_M would leave <0.5 GB
    assert recommend(builds, DEFAULT_LIMIT, DEFAULT_LIMIT, "gguf").quant == "UD-Q3_K_XL"
    assert recommend(builds, DEFAULT_LIMIT, RAISED, "mlx").quant == "4bit"
    official_35b = next(b for b in HOLO4_35B.fallback if b.official)
    assert fit(official_35b, DEFAULT_LIMIT, RAISED) == "too_large"  # 21.3 GB does not fit 24 GB
    # never recommend below ~3 bits per weight
    tiny = Build(id="x:1", model_id="m", backend="gguf", repo="x", quant="UD-IQ1_S", source="s",
                 files=[{"path": "a", "size": GB}])
    assert recommend([tiny], DEFAULT_LIMIT, RAISED) is None


def test_legacy_quants_are_not_preferred():
    def b(q, gb):
        return Build(id=f"r:{q}", model_id="m", backend="gguf", repo="r", quant=q, source="s",
                     files=[{"path": q, "size": int(gb * GB)}])

    assert recommend([b("Q4_0", 16.0), b("Q4_K_S", 15.5)], 30, 30).quant == "Q4_K_S"
    assert recommend([b("Q8_0", 28.0), b("Q6_K", 22.0)], 40, 40).quant == "Q8_0"


def test_every_model_has_working_fallbacks():
    for m in MODELS.values():
        assert m.fallback and {b.model_id for b in m.fallback} == {m.id}
        assert {b.repo for b in m.fallback} <= {s.repo for s in m.sources}
        assert recommend(m.fallback, DEFAULT_LIMIT, RAISED) is not None


def test_hub_index_fetches_caches_and_falls_back(tmp_path):
    trees = {"unsloth/Qwen3.8-27B-GGUF": UNSLOTH_TREE, "mlx-community/Qwen3.8-27B-4bit": MLX_ROOT_TREE}
    calls = []

    def handler(request: httpx.Request):
        repo = request.url.path.split("/api/models/")[1].split("/tree/")[0]
        calls.append(repo)
        if repo in trees:
            return httpx.Response(200, json=trees[repo])
        return httpx.Response(500, text="boom")

    cache = tmp_path / "hub.json"
    hub = HubIndex(cache, client=httpx.Client(transport=httpx.MockTransport(handler)))
    before = {b.id for b in hub.builds(QWEN38_27B)}
    assert before == {b.id for b in QWEN38_27B.fallback}  # nothing fetched yet
    result = hub.refresh()
    assert result["fetched"] == 2 and len(result["errors"]) == len(hub.repos()) - 2
    qwen = hub.builds(QWEN38_27B)
    quants = {(b.repo, b.quant) for b in qwen}
    assert ("unsloth/Qwen3.8-27B-GGUF", "BF16") in quants  # from the live listing
    assert ("mlx-community/Qwen3.8-27B-mxfp4", "mxfp4") in quants  # unreachable repo: fallback kept
    assert hub.find("unsloth/Qwen3.8-27B-GGUF:Qwen3.8-27B-UD-Q3_K_XL.gguf").quant == "UD-Q3_K_XL"
    # the cache survives a restart and is not refetched while fresh
    n = len(calls)
    hub2 = HubIndex(cache, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert {b.id for b in hub2.builds(QWEN38_27B)} == {b.id for b in qwen}
    hub2.refresh()
    assert all(r not in calls[n:] for r in trees)
    assert json.loads(cache.read_text())["unsloth/Qwen3.8-27B-GGUF"]["tree"]


def test_build_round_trips_through_settings():
    b = QWEN38_27B.fallback[0]
    assert Build.from_dict(json.loads(json.dumps(b.to_dict()))) == b


# -- servers --------------------------------------------------------------------

def test_build_command_only_passes_supported_flags():
    supported = {"--jinja", "--parallel", "--alias", "--cache-type-k"}
    cmd = build_command("/opt/homebrew/bin/llama-server", Path("/m/model.gguf"), Path("/m/mmproj.gguf"),
                        18080, 32768, "holo4-35b-a3b", supported, ["--threads", "8"])
    assert cmd[:3] == ["/opt/homebrew/bin/llama-server", "--model", "/m/model.gguf"]
    assert "--mmproj" in cmd and "/m/mmproj.gguf" in cmd
    assert cmd[cmd.index("--port") + 1] == "18080"
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert "--jinja" in cmd and "--cache-type-k" in cmd
    assert "--image-min-tokens" not in cmd and "--cache-ram" not in cmd
    assert cmd[-2:] == ["--threads", "8"]


def test_build_command_user_args_override_defaults():
    supported = {"--parallel", "--cache-type-k"}
    cmd = build_command("llama-server", Path("a"), Path("b"), 1, 2, "x", supported, ["--parallel", "2"])
    assert cmd.count("--parallel") == 1
    assert cmd[-2:] == ["--parallel", "2"]


def test_two_slots_only_with_a_unified_kv_buffer():
    cmd = build_command("llama-server", Path("a"), Path("b"), 1, 32768, "x", {"--kv-unified"})
    assert cmd[cmd.index("--parallel") + 1] == "2" and "--kv-unified" in cmd
    cmd = build_command("llama-server", Path("a"), Path("b"), 1, 32768, "x", set())
    assert cmd[cmd.index("--parallel") + 1] == "1" and "--kv-unified" not in cmd


def test_mlx_command_binds_to_localhost():
    cmd = mlx_command(Path("/m/Qwen3.8-27B-4bit"), 18080, 32768,
                      {"--max-kv-size", "--enable-thinking", "--top-logprobs-k"})
    assert cmd[1:3] == ["-m", "mlx_vlm.server"]
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"  # mlx-vlm defaults to 0.0.0.0
    assert cmd[cmd.index("--model") + 1] == "/m/Qwen3.8-27B-4bit"
    assert cmd[cmd.index("--max-kv-size") + 1] == "32768"
    assert "--enable-thinking" in cmd and cmd[cmd.index("--top-logprobs-k") + 1] == "1"
    assert "--max-kv-size" not in mlx_command(Path("/m"), 1, 2, set())


def test_server_flavor_and_model_name_follow_the_build(paths):
    from localcua.config import Settings
    from localcua.models.server import ModelServer

    s = Settings()
    server = ModelServer(paths, lambda: s)
    assert server.flavor == "llamacpp"
    mlx = next(b for b in QWEN38_27B.fallback if b.backend == "mlx")
    s.model_id, s.variant_id, s.build = mlx.model_id, mlx.id, mlx.to_dict()
    assert server.flavor == "mlx"
    assert server.model_name.endswith("mlx-community__Qwen3.8-27B-mxfp4")
    s.server.external_base_url = "http://localhost:1234/v1"
    assert server.flavor == "openai"


# -- Inkling 2 Mini (optional) ------------------------------------------------------

INKLING_TREE = [
    f("Inkling-2-Mini-UD-IQ3_XXS.gguf", 11.66), f("Inkling-2-Mini-UD-IQ4_XS.gguf", 15.73),
    f("mmproj-BF16.gguf", 0.64), f("mmproj-F16.gguf", 0.64), f("mmproj-F32.gguf", 1.27),
    f("dspark-Inkling-2-Mini-Q8_0.gguf", 0.40), f("dspark/dspark-Inkling-2-Mini-BF16.gguf", 0.75),
    # same tensors in mainline llama.cpp's layout; named so tools do not mix the two up
    f("Mainline_Support/Inkling-2-Mini-UD-IQ4_XS.gguf_file", 15.73), f("Mainline_Support/README.md", 0.0001),
]


def test_inkling_builds_skip_drafters_and_mainline_copies():
    from localcua.models.catalog import INKLING_2_MINI

    src = INKLING_2_MINI.sources[0]
    builds = {b.quant: b for b in builds_from_tree(INKLING_2_MINI, src, INKLING_TREE)}
    assert set(builds) == {"UD-IQ3_XXS", "UD-IQ4_XS"}
    assert builds["UD-IQ4_XS"].mmproj_file == "mmproj-F16.gguf"
    # its looped layers need far more context memory than Holo4: 4.5 GB, not 1.5
    assert builds["UD-IQ4_XS"].required_gb == round(15.73 + 0.64 + 4.5, 2)
    assert fit(builds["UD-IQ4_XS"], DEFAULT_LIMIT, RAISED) == "too_large"
    assert recommend(builds.values(), DEFAULT_LIMIT, RAISED).quant == "UD-IQ3_XXS"


def test_inkling_runs_on_unsloths_llama_server_only(tmp_path, monkeypatch):
    from localcua.models.catalog import INKLING_2_MINI
    from localcua.models.server import llama_server_for

    monkeypatch.setenv("HOME", str(tmp_path))
    inkling = INKLING_2_MINI.fallback[0]
    binary, problem = llama_server_for(inkling, "")
    assert binary is None and "Unsloth's llama.cpp" in problem  # never the Homebrew one
    configured = tmp_path / "my-build" / "llama-server"
    configured.parent.mkdir()
    configured.write_text("")
    assert llama_server_for(inkling, str(configured)) == (str(configured), "")
    fork = tmp_path / "models/llama-unsloth/llama.cpp/llama-server"
    fork.parent.mkdir(parents=True)
    fork.write_text("")
    assert llama_server_for(inkling, str(configured)) == (str(fork), "")  # its own build first
    # other models keep using the configured or PATH llama-server
    assert llama_server_for(HOLO4_35B.fallback[0], str(configured)) == (str(configured), "")
