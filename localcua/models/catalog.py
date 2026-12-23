"""The models you can run, and every build of them that exists on Hugging Face.

Four models:

* Holo4 35B-A3B: H Company's fast mixture-of-experts computer-use model.
* Holo4 27B: H Company's stronger dense computer-use model (non-commercial).
* Qwen3.8 27B: the open base model Holo4 27B was trained from (Apache 2.0). It
  uses the same chat template as Holo4 27B, so the harness drives it unchanged.
* Inkling 2 Mini (optional): Thinking Machines Lab's general multimodal model.
  Unsloth's GGUFs of it need Unsloth's own llama.cpp build (see ``llama_server``).

Each model lists the repos that publish builds of it, in two formats:

* GGUF, served by llama.cpp (``llama-server``) on Metal: H Company's official
  files, unsloth's Dynamic ("UD-") quants, bartowski / mradermacher imatrix quants,
  ggml-org and LM Studio builds;
* MLX, served by mlx-vlm on Apple Silicon. On M5 Macs MLX can use the GPU's
  Neural Accelerators for prompt processing.

Builds are read live from each repo's file list (see hub.py), so every
quantization a repo publishes shows up. The ``fallback`` lists below are known
builds used before the first fetch or when offline.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional

# Runtime memory on top of the weights: KV cache, compute buffers and image
# encoder activations at a 32k context. MLX keeps somewhat more around.
OVERHEAD_GB = {"gguf": 1.5, "mlx": 2.0}
# Only recommend a build that leaves at least this much spare.
HEADROOM_GB = 0.5
MIN_RECOMMENDED_BITS = 3


@dataclass(frozen=True)
class Source:
    repo: str
    backend: str  # "gguf" | "mlx"
    label: str
    official: bool = False


@dataclass
class Build:
    id: str  # "<repo>:<path or folder>", stable across refreshes
    model_id: str
    backend: str  # "gguf" | "mlx"
    repo: str
    quant: str
    source: str
    files: list[dict] = field(default_factory=list)  # [{"path", "size"}] weights (gguf) or the whole model folder (mlx)
    official: bool = False
    subdir: str = ""  # mlx: the model folder inside the repo ("" = repo root)
    mmproj_repo: str = ""  # gguf: the vision encoder
    mmproj_file: str = ""
    mmproj_size: int = 0

    @property
    def size_gb(self) -> float:
        return round(sum(f["size"] for f in self.files) / 1e9, 2)

    @property
    def download_gb(self) -> float:
        return round(self.size_gb + self.mmproj_size / 1e9, 2)

    @property
    def required_gb(self) -> float:
        spec = MODELS.get(self.model_id)
        overhead = spec.overhead_gb if spec is not None and spec.overhead_gb else OVERHEAD_GB[self.backend]
        return round(self.download_gb + overhead, 2)

    @property
    def bits(self) -> Optional[float]:
        return quant_bits(self.quant)

    @property
    def quality(self) -> str:
        b = self.bits
        if b is None:
            return ""
        if b < 3:
            return "low"
        if b < 4:
            return "good"
        if b < 5:
            return "great"
        if b < 8:
            return "excellent"
        return "near-lossless"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(size_gb=self.size_gb, download_gb=self.download_gb, required_gb=self.required_gb,
                 bits=self.bits, quality=self.quality)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Build":
        names = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass(frozen=True)
class ModelSpec:
    id: str  # also the prompt-format name sent to the harness
    name: str
    hf_page: str
    license: str
    commercial_use: bool
    architecture: str
    summary: str
    speed: str
    benchmarks: dict
    reasoning_effort_supported: bool
    sampling: dict  # recommended sampling for agent loops
    mmproj_repo: str  # vision encoder for GGUF repos that ship none
    mmproj_file: str
    mmproj_size: int
    sources: tuple[Source, ...]
    fallback: tuple[Build, ...] = ()
    agent_name: str = "Holo, a computer-use agent"
    note: str = ""
    # GGUFs that only a particular llama.cpp build can load: where to look for its
    # llama-server, and what to tell you when none is there. Empty: any llama-server.
    llama_server: tuple[str, ...] = ()
    llama_server_help: str = ""
    # Sent as reasoning_effort when thinking is off, for templates that think unless told not to.
    no_thinking_effort: str = ""
    # GPU memory on top of the weights at a 32k context, when OVERHEAD_GB is far off for this model.
    overhead_gb: float = 0.0
    # Appended to the system prompt for models that need the harness spelled out.
    prompt_note: str = ""


def _gguf(model_id: str, repo: str, source: str, path: str, size_gb: float, quant: str,
          mmproj: tuple[str, str, float], official: bool = False) -> Build:
    return Build(id=f"{repo}:{path}", model_id=model_id, backend="gguf", repo=repo, quant=quant,
                 source=source, files=[{"path": path, "size": int(size_gb * 1e9)}], official=official,
                 mmproj_repo=mmproj[0], mmproj_file=mmproj[1], mmproj_size=int(mmproj[2] * 1e9))


def _mlx(model_id: str, repo: str, source: str, subdir: str, size_gb: float, quant: str) -> Build:
    # Fallback MLX entries only know the total size; hub.py fills in the real file list.
    return Build(id=f"{repo}:{subdir or '.'}", model_id=model_id, backend="mlx", repo=repo,
                 quant=quant, source=source, subdir=subdir,
                 files=[{"path": posixpath.join(subdir, "model.safetensors"), "size": int(size_gb * 1e9)}])


H35_MM = ("Hcompany/Holo4-35B-A3B-GGUF", "mmproj.f16.gguf", 0.90)
H27_MM = ("Hcompany/Holo4-27B-GGUF", "mmproj.f16.gguf", 0.93)
Q27_MM = ("unsloth/Qwen3.8-27B-GGUF", "mmproj-F16.gguf", 0.93)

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
    reasoning_effort_supported=False,
    sampling={"temperature": 0.8},
    mmproj_repo=H35_MM[0], mmproj_file=H35_MM[1], mmproj_size=int(H35_MM[2] * 1e9),
    sources=(
        Source("Hcompany/Holo4-35B-A3B-GGUF", "gguf", "H Company", official=True),
        Source("mradermacher/Holo4-35B-A3B-i1-GGUF", "gguf", "mradermacher imatrix"),
        Source("mradermacher/Holo4-35B-A3B-GGUF", "gguf", "mradermacher"),
        Source("bartowski/Hcompany_Holo4-35B-A3B-GGUF", "gguf", "bartowski imatrix"),
        Source("abenzerps/Holo4-35B-A3B-MLX", "mlx", "abenzerps MLX"),
    ),
    fallback=(
        _gguf("holo4-35b-a3b", "mradermacher/Holo4-35B-A3B-i1-GGUF", "mradermacher imatrix",
              "Holo4-35B-A3B.i1-IQ3_XXS.gguf", 13.62, "IQ3_XXS", H35_MM),
        _gguf("holo4-35b-a3b", "mradermacher/Holo4-35B-A3B-i1-GGUF", "mradermacher imatrix",
              "Holo4-35B-A3B.i1-IQ3_M.gguf", 15.44, "IQ3_M", H35_MM),
        _gguf("holo4-35b-a3b", "mradermacher/Holo4-35B-A3B-i1-GGUF", "mradermacher imatrix",
              "Holo4-35B-A3B.i1-IQ4_XS.gguf", 18.73, "IQ4_XS", H35_MM),
        _gguf("holo4-35b-a3b", "Hcompany/Holo4-35B-A3B-GGUF", "H Company", "q4_k_m.gguf", 21.30,
              "Q4_K_M", H35_MM, official=True),
        _mlx("holo4-35b-a3b", "abenzerps/Holo4-35B-A3B-MLX", "abenzerps MLX", "Holo4-35B-A3B-MLX-4bit",
             20.41, "4bit"),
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
    reasoning_effort_supported=True,
    sampling={"temperature": 0.8},
    mmproj_repo=H27_MM[0], mmproj_file=H27_MM[1], mmproj_size=int(H27_MM[2] * 1e9),
    sources=(
        Source("Hcompany/Holo4-27B-GGUF", "gguf", "H Company", official=True),
        Source("mradermacher/Holo4-27B-i1-GGUF", "gguf", "mradermacher imatrix"),
        Source("mradermacher/Holo4-27B-GGUF", "gguf", "mradermacher"),
        Source("abenzerps/Holo4-27B-MLX", "mlx", "abenzerps MLX"),
    ),
    fallback=(
        _gguf("holo4-27b", "mradermacher/Holo4-27B-i1-GGUF", "mradermacher imatrix",
              "Holo4-27B.i1-IQ3_M.gguf", 12.58, "IQ3_M", H27_MM),
        _gguf("holo4-27b", "mradermacher/Holo4-27B-i1-GGUF", "mradermacher imatrix",
              "Holo4-27B.i1-IQ4_XS.gguf", 15.08, "IQ4_XS", H27_MM),
        _gguf("holo4-27b", "Hcompany/Holo4-27B-GGUF", "H Company", "q4_k_m.gguf", 16.88, "Q4_K_M",
              H27_MM, official=True),
        _mlx("holo4-27b", "abenzerps/Holo4-27B-MLX", "abenzerps MLX", "Holo4-27B-MLX-4bit", 16.05, "4bit"),
    ),
)

QWEN38_27B = ModelSpec(
    id="qwen3.8-27b",
    name="Qwen3.8 27B",
    hf_page="https://huggingface.co/Qwen/Qwen3.8-27B",
    license="Apache 2.0",
    commercial_use=True,
    architecture="Dense 27B vision-language model (the base of Holo4 27B)",
    summary="The open base model Holo4 27B was trained from, with the same chat template and "
    "tool format. Not specialized for computer use the way Holo4 is, but Apache 2.0 licensed "
    "and with the widest choice of builds, including unsloth Dynamic and MLX.",
    speed="slow",
    benchmarks={"OSWorld-Verified": 84.3, "AndroidWorld": 81.9},
    reasoning_effort_supported=True,
    # Qwen's recommended sampling for thinking mode.
    sampling={"temperature": 1.0, "top_p": 0.95, "top_k": 20},
    mmproj_repo=Q27_MM[0], mmproj_file=Q27_MM[1], mmproj_size=int(Q27_MM[2] * 1e9),
    sources=(
        Source("unsloth/Qwen3.8-27B-GGUF", "gguf", "unsloth"),
        Source("bartowski/Qwen3.8-27B-GGUF", "gguf", "bartowski imatrix"),
        Source("ggml-org/Qwen3.8-27B-GGUF", "gguf", "ggml-org"),
        Source("lmstudio-community/Qwen3.8-27B-GGUF", "gguf", "LM Studio"),
        Source("mlx-community/Qwen3.8-27B-mxfp4", "mlx", "mlx-community"),
        Source("mlx-community/Qwen3.8-27B-4bit", "mlx", "mlx-community"),
        Source("mlx-community/Qwen3.8-27B-8bit", "mlx", "mlx-community"),
        Source("mlx-community/Qwen3.8-27B-bf16", "mlx", "mlx-community"),
        Source("lmstudio-community/Qwen3.8-27B-MLX-4bit", "mlx", "LM Studio MLX"),
        Source("lmstudio-community/Qwen3.8-27B-MLX-5bit", "mlx", "LM Studio MLX"),
        Source("lmstudio-community/Qwen3.8-27B-MLX-6bit", "mlx", "LM Studio MLX"),
        Source("lmstudio-community/Qwen3.8-27B-MLX-8bit", "mlx", "LM Studio MLX"),
    ),
    fallback=tuple(
        _gguf("qwen3.8-27b", "unsloth/Qwen3.8-27B-GGUF", "unsloth", f"Qwen3.8-27B-{q}.gguf", s, q, Q27_MM)
        for q, s in (("UD-IQ2_XXS", 7.27), ("UD-Q2_K_XL", 9.83), ("UD-IQ3_XXS", 10.93), ("UD-IQ3_S", 12.04),
                     ("UD-Q3_K_XL", 13.15), ("UD-IQ4_XS", 14.25), ("UD-Q4_K_S", 15.36), ("UD-Q4_K_M", 16.46),
                     ("UD-Q4_K_XL", 17.56))
    ) + (
        _mlx("qwen3.8-27b", "mlx-community/Qwen3.8-27B-mxfp4", "mlx-community", "", 15.21, "mxfp4"),
        _mlx("qwen3.8-27b", "mlx-community/Qwen3.8-27B-4bit", "mlx-community", "", 16.05, "4bit"),
    ),
    agent_name="a computer-use agent",
    note="Base Qwen has not been tuned on this harness the way Holo4 has; expect more misclicks.",
)

INK_MM = ("unsloth/Inkling-2-Mini-GGUF", "mmproj-F16.gguf", 0.64)
UNSLOTH_LLAMA = ("~/models/llama-unsloth/llama.cpp/llama-server",)

INKLING_2_MINI = ModelSpec(
    id="inkling-2-mini",
    name="Inkling 2 Mini",
    hf_page="https://huggingface.co/thinkingmachines/Inkling-2-Mini",
    license="Apache 2.0",
    commercial_use=True,
    architecture="Looped Mixture-of-Experts, 26.4B total / 3.4B active (middle 12 layers run 3 times)",
    summary="Optional. Thinking Machines Lab's general-purpose model that sees images and calls "
    "tools. Not trained for computer use the way Holo4 is: on a 24 GB M5 Pro it generated about "
    "30 tokens/s against Holo4 35B-A3B's 88, and needs much more memory for its context.",
    speed="medium",
    benchmarks={"ScreenSpot Pro": 76.5},
    reasoning_effort_supported=True,  # its template takes low / medium / xhigh as they are
    # The model card's recommended sampling: temperature 1, no truncation.
    sampling={"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0},
    mmproj_repo=INK_MM[0], mmproj_file=INK_MM[1], mmproj_size=int(INK_MM[2] * 1e9),
    sources=(Source("unsloth/Inkling-2-Mini-GGUF", "gguf", "Unsloth"),),
    fallback=tuple(
        _gguf("inkling-2-mini", "unsloth/Inkling-2-Mini-GGUF", "Unsloth", f"Inkling-2-Mini-{q}.gguf", s, q, INK_MM)
        for q, s in (("UD-IQ3_XXS", 11.66), ("UD-Q3_K_XL", 13.63), ("UD-IQ4_XS", 15.73),
                     ("UD-Q4_K_M", 16.61), ("UD-Q4_K_XL", 17.63))
    ),
    agent_name="a computer-use agent",
    note="Needs Unsloth's llama.cpp build: these GGUFs use Unsloth's looped layout, which "
    "Homebrew's llama.cpp cannot load. Expect more misclicks than Holo4.",
    llama_server=UNSLOTH_LLAMA,
    llama_server_help=("Inkling 2 Mini needs Unsloth's llama.cpp build. Unpack Unsloth's prebuilt "
                       "llama.cpp into ~/models/llama-unsloth/llama.cpp/, or set its llama-server "
                       "as the server binary in Settings."),
    no_thinking_effort="none",
    # Measured on a 24 GB M5 Pro with Unsloth's build: 4.4 GB of KV cache and compute buffers
    # at 32k without images (its looped layers make the buffers large), plus the image encoder's.
    overhead_gb=4.5,
    # Without this it sometimes answers in screenshot pixels (3 of 6 clicks in a test); with it,
    # every click it made landed on its target.
    prompt_note=("Coordinates: every x and y you give is an integer from 0 to 1000 measured across "
                 "the screenshot, whatever its pixel size: (0, 0) is the top-left corner and "
                 "(1000, 1000) the bottom-right. x = 500 is the horizontal middle. Never give pixel "
                 "coordinates."),
)

MODELS: dict[str, ModelSpec] = {m.id: m for m in (HOLO4_35B, HOLO4_27B, QWEN38_27B, INKLING_2_MINI)}


def get_model(model_id: str) -> ModelSpec:
    try:
        return MODELS[model_id]
    except KeyError:
        raise KeyError(f"Unknown model {model_id!r}. Choose one of: {', '.join(MODELS)}") from None


# -- reading builds out of a repo's file list -------------------------------------

SKIP_GGUF = re.compile(r"(mmproj|imatrix|(^|[/_.-])mtp[-_.]|(^|/)mtp/|dflash|dspark|draft|eagle)", re.I)
SHARD = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)
QUANT = re.compile(r"(UD-)?(IQ\d_[A-Z0-9]+(?:_[A-Z0-9]+)?|Q\d_K(?:_[A-Z0-9]+)?|Q\d_\d|TQ\d_\d|MXFP4(?:_MOE)?|BF16|F16|F32)",
                   re.I)
MLX_QUANT = re.compile(r"(OptiQ-\dbit|\d+bit(?:-DWQ)?|mxfp\d|nvfp\d|bf16|fp16)", re.I)
MMPROJ_PREFERENCE = ("f16", "bf16", "q8_0")
SKIP_MLX_FILES = re.compile(r"(\.md$|\.png$|\.jpe?g$|\.gif$|^\.gitattributes$|/\.gitattributes$)", re.I)


def quant_label(path: str) -> str:
    stem = posixpath.basename(path)
    stem = re.sub(r"\.gguf$", "", stem, flags=re.I)
    matches = list(QUANT.finditer(stem))
    if not matches:
        return stem
    m = matches[-1]
    return ((m.group(1) or "") + m.group(2)).upper()


def quant_bits(quant: str) -> Optional[float]:
    q = quant.upper()
    if q in ("BF16", "F16", "FP16"):
        return 16.0
    if q == "F32":
        return 32.0
    m = re.search(r"(\d+)BIT", q) or re.search(r"(?:MXFP|NVFP)(\d)", q) or re.search(r"I?Q(\d)", q) \
        or re.search(r"TQ(\d)", q)
    return float(m.group(1)) if m else None


def _files(tree: Iterable[dict]) -> list[tuple[str, int]]:
    out = []
    for x in tree:
        if x.get("type", "file") != "file":
            continue
        size = x.get("size") or (x.get("lfs") or {}).get("size") or 0
        out.append((x["path"], int(size)))
    return out


def _pick_mmproj(files: list[tuple[str, int]]) -> Optional[tuple[str, int]]:
    cands = [(p, s) for p, s in files if "mmproj" in posixpath.basename(p).lower() and p.lower().endswith(".gguf")]
    for pref in MMPROJ_PREFERENCE:
        for p, s in cands:
            if re.search(rf"(^|[-_.]){pref}\.gguf$", posixpath.basename(p).lower()):
                return p, s
    return cands[0] if cands else None


def gguf_builds(model: ModelSpec, source: Source, tree: Iterable[dict]) -> list[Build]:
    files = _files(tree)
    own = _pick_mmproj(files)
    mm_repo, mm_file, mm_size = ((source.repo, own[0], own[1]) if own
                                 else (model.mmproj_repo, model.mmproj_file, model.mmproj_size))
    groups: dict[str, list[tuple[str, int]]] = {}
    totals: dict[str, int] = {}
    for path, size in files:
        if not path.lower().endswith(".gguf") or SKIP_GGUF.search(path):
            continue
        m = SHARD.search(path)
        key = SHARD.sub(".gguf", path) if m else path
        groups.setdefault(key, []).append((path, size))
        if m:
            totals[key] = int(m.group(2))
    builds = []
    for key, parts in groups.items():
        if key in totals and len(parts) != totals[key]:
            continue  # incomplete split upload
        parts.sort()
        builds.append(Build(
            id=f"{source.repo}:{key}", model_id=model.id, backend="gguf", repo=source.repo,
            quant=quant_label(key), source=source.label, official=source.official,
            files=[{"path": p, "size": s} for p, s in parts],
            mmproj_repo=mm_repo, mmproj_file=mm_file, mmproj_size=mm_size))
    return builds


def mlx_builds(model: ModelSpec, source: Source, tree: Iterable[dict]) -> list[Build]:
    files = _files(tree)
    folders = sorted({posixpath.dirname(p) for p, _ in files if posixpath.basename(p) == "config.json"})
    builds = []
    for folder in folders:
        if folder:
            members = [(p, s) for p, s in files if posixpath.dirname(p) == folder]
        else:
            members = [(p, s) for p, s in files if "/" not in p]
        names = {posixpath.basename(p) for p, _ in members}
        has_weights = any(n.endswith(".safetensors") for n in names)
        has_vision = bool(names & {"preprocessor_config.json", "processor_config.json"})
        if not (has_weights and has_vision):
            continue  # text-only conversions cannot see screenshots
        keep = [(p, s) for p, s in members if not SKIP_MLX_FILES.search(p)]
        label = folder or source.repo.split("/")[-1]
        m = MLX_QUANT.search(label) or MLX_QUANT.search(source.repo)
        builds.append(Build(
            id=f"{source.repo}:{folder or '.'}", model_id=model.id, backend="mlx", repo=source.repo,
            quant=m.group(1) if m else label, source=source.label, official=source.official,
            subdir=folder, files=[{"path": p, "size": s} for p, s in keep]))
    return builds


def builds_from_tree(model: ModelSpec, source: Source, tree: Iterable[dict]) -> list[Build]:
    return (mlx_builds if source.backend == "mlx" else gguf_builds)(model, source, tree)


# -- fitting builds to this Mac -----------------------------------------------------

def fit(build: Build, gpu_limit_gb: float, raisable_gb: float) -> str:
    """'fits' now, 'needs_raise' (once the GPU memory limit is raised), or 'too_large'."""
    need = build.required_gb
    if need <= gpu_limit_gb:
        return "fits"
    if need <= raisable_gb:
        return "needs_raise"
    return "too_large"


def recommend(builds: Iterable[Build], gpu_limit_gb: float, raisable_gb: float,
              backend: Optional[str] = None) -> Optional[Build]:
    """The highest-quality build that fits with headroom (at least ~3 bits per weight)."""
    budget = max(gpu_limit_gb, raisable_gb) - HEADROOM_GB
    best: Optional[Build] = None
    for b in builds:
        if backend and b.backend != backend:
            continue
        if (b.bits or 0) < MIN_RECOMMENDED_BITS or b.required_gb > budget:
            continue
        if best is None or _rank(b) > _rank(best):
            best = b
    return best


def is_legacy(quant: str) -> bool:
    """Q4_0 / Q4_1 / Q5_0 style quants: usually beaten by K and IQ quants of the same size."""
    return bool(re.fullmatch(r"(UD-)?Q[45]_[01]", quant.upper()))


def _rank(b: Build) -> tuple:
    return (not is_legacy(b.quant), b.size_gb, b.official)
