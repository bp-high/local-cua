"""The two Holo4 models and the GGUF builds that make sense on Apple Silicon.

Sizes are the exact file sizes on Hugging Face. The official H Company Q4_K_M
builds need more memory than a 24 GB Mac can give the GPU, so smaller
imatrix quantizations (mradermacher) are offered next to them.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

# KV cache + compute buffers + image encoder activations at 32k context.
RUNTIME_OVERHEAD_GB = 1.5


@dataclass(frozen=True)
class Variant:
    id: str
    quant: str
    repo: str
    filename: str
    size_gb: float
    quality: str
    official: bool = False


@dataclass(frozen=True)
class ModelSpec:
    id: str  # also the Holo prompt-format name (holo4-35b-a3b / holo4-27b)
    name: str
    hf_page: str
    license: str
    commercial_use: bool
    architecture: str
    summary: str
    speed: str
    benchmarks: dict
    mmproj_repo: str
    mmproj_file: str
    mmproj_size_gb: float
    reasoning_effort_supported: bool
    variants: tuple[Variant, ...] = field(default_factory=tuple)

    def variant(self, variant_id: str) -> Variant:
        for v in self.variants:
            if v.id == variant_id:
                return v
        raise KeyError(f"{self.id} has no variant {variant_id!r}")


HOLO4_35B = ModelSpec(
    id="holo4-35b-a3b",
    name="Holo4 35B-A3B",
    hf_page="https://huggingface.co/Hcompany/Holo4-35B-A3B",
    license="Apache 2.0",
    commercial_use=True,
    architecture="Mixture-of-Experts, 35B total / 3B active (Qwen3.6 MoE)",
    summary="Fast. Only 3B parameters are active per token, so each step is quick on a Mac. "
    "The best fit for everyday desktop and web tasks.",
    speed="fast",
    benchmarks={"OSWorld": 80.8, "OSWorld 2.0": 30.9, "AndroidWorld": 77.6},
    mmproj_repo="Hcompany/Holo4-35B-A3B-GGUF",
    mmproj_file="mmproj.f16.gguf",
    mmproj_size_gb=0.90,
    reasoning_effort_supported=False,
    variants=(
        Variant("iq3_xxs", "IQ3_XXS", "mradermacher/Holo4-35B-A3B-i1-GGUF",
                "Holo4-35B-A3B.i1-IQ3_XXS.gguf", 13.62, "good"),
        Variant("iq3_m", "IQ3_M", "mradermacher/Holo4-35B-A3B-i1-GGUF",
                "Holo4-35B-A3B.i1-IQ3_M.gguf", 15.44, "better"),
        Variant("iq4_xs", "IQ4_XS", "mradermacher/Holo4-35B-A3B-i1-GGUF",
                "Holo4-35B-A3B.i1-IQ4_XS.gguf", 18.73, "great"),
        Variant("q4_k_m", "Q4_K_M", "Hcompany/Holo4-35B-A3B-GGUF",
                "q4_k_m.gguf", 21.30, "best (official)", official=True),
    ),
)

HOLO4_27B = ModelSpec(
    id="holo4-27b",
    name="Holo4 27B",
    hf_page="https://huggingface.co/Hcompany/Holo4-27B",
    license="CC BY-NC 4.0 (non-commercial)",
    commercial_use=False,
    architecture="Dense 27B (Qwen3.8)",
    summary="Smarter but slower. The stronger planner on long, multi-app tasks. All 27B "
    "parameters run on every token, so expect several times slower steps than 35B-A3B.",
    speed="slow",
    benchmarks={"OSWorld": 85.2, "OSWorld 2.0": 61.7, "AndroidWorld": 85.1},
    mmproj_repo="Hcompany/Holo4-27B-GGUF",
    mmproj_file="mmproj.f16.gguf",
    mmproj_size_gb=0.93,
    reasoning_effort_supported=True,
    variants=(
        Variant("iq3_m", "IQ3_M", "mradermacher/Holo4-27B-i1-GGUF",
                "Holo4-27B.i1-IQ3_M.gguf", 12.58, "good"),
        Variant("iq4_xs", "IQ4_XS", "mradermacher/Holo4-27B-i1-GGUF",
                "Holo4-27B.i1-IQ4_XS.gguf", 15.08, "great"),
        Variant("q4_k_m", "Q4_K_M", "Hcompany/Holo4-27B-GGUF",
                "q4_k_m.gguf", 16.88, "best (official)", official=True),
    ),
)

MODELS: dict[str, ModelSpec] = {m.id: m for m in (HOLO4_35B, HOLO4_27B)}


def get_model(model_id: str) -> ModelSpec:
    try:
        return MODELS[model_id]
    except KeyError:
        raise KeyError(f"Unknown model {model_id!r}. Choose one of: {', '.join(MODELS)}") from None


def required_gb(model: ModelSpec, variant: Variant) -> float:
    return round(variant.size_gb + model.mmproj_size_gb + RUNTIME_OVERHEAD_GB, 2)


def fit(model: ModelSpec, variant: Variant, gpu_limit_gb: float, raisable_gb: float) -> str:
    """'fits' now, 'needs_raise' (fits once the GPU limit is raised), or 'too_large'."""
    need = required_gb(model, variant)
    if need <= gpu_limit_gb:
        return "fits"
    if need <= raisable_gb:
        return "needs_raise"
    return "too_large"


def recommend(model: ModelSpec, gpu_limit_gb: float, raisable_gb: float) -> Optional[Variant]:
    """Largest build that fits after raising the limit, else the largest that fits now."""
    best: Optional[Variant] = None
    for v in model.variants:
        if fit(model, v, gpu_limit_gb, raisable_gb) != "too_large":
            if best is None or v.size_gb > best.size_gb:
                best = v
    return best


def catalog_for(gpu_limit_gb: float, raisable_gb: float) -> list[dict]:
    out = []
    for m in MODELS.values():
        rec = recommend(m, gpu_limit_gb, raisable_gb)
        d = asdict(m)
        d["variants"] = [
            {
                **asdict(v),
                "required_gb": required_gb(m, v),
                "fit": fit(m, v, gpu_limit_gb, raisable_gb),
                "recommended": rec is not None and v.id == rec.id,
            }
            for v in m.variants
        ]
        out.append(d)
    return out
