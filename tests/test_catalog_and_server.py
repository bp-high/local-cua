from pathlib import Path

from localcua.models.catalog import HOLO4_27B, HOLO4_35B, catalog_for, fit, recommend, required_gb
from localcua.models.server import build_command
from localcua.system import default_gpu_fraction

# A 24 GB M5 Pro: Metal may use ~2/3 of RAM by default; raising leaves 5 GB for macOS.
RAM = 24.0
DEFAULT_LIMIT = RAM * default_gpu_fraction(RAM)
RAISED = RAM - 5


def test_24gb_mac_cannot_fit_official_35b_q4():
    assert fit(HOLO4_35B, HOLO4_35B.variant("q4_k_m"), DEFAULT_LIMIT, RAISED) == "too_large"


def test_24gb_mac_recommendations():
    assert recommend(HOLO4_35B, DEFAULT_LIMIT, RAISED).id == "iq3_m"
    assert recommend(HOLO4_27B, DEFAULT_LIMIT, RAISED).id == "iq4_xs"
    # Without raising the limit, there is still something that fits for each model.
    assert recommend(HOLO4_35B, DEFAULT_LIMIT, DEFAULT_LIMIT).id == "iq3_xxs"
    assert recommend(HOLO4_27B, DEFAULT_LIMIT, DEFAULT_LIMIT).id == "iq3_m"


def test_big_mac_gets_official_builds():
    assert recommend(HOLO4_35B, 48, 59).id == "q4_k_m"
    assert recommend(HOLO4_27B, 48, 59).id == "q4_k_m"


def test_catalog_shape():
    cat = catalog_for(DEFAULT_LIMIT, RAISED)
    assert [m["id"] for m in cat] == ["holo4-35b-a3b", "holo4-27b"]
    for m in cat:
        assert sum(v["recommended"] for v in m["variants"]) == 1
        for v in m["variants"]:
            assert v["required_gb"] > v["size_gb"]
    assert required_gb(HOLO4_35B, HOLO4_35B.variant("iq3_m")) == round(15.44 + 0.90 + 1.5, 2)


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
