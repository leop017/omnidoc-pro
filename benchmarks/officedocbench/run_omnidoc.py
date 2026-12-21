#!/usr/bin/env python3
"""Run OfficeDocBench v2.1 for OmniDoc Pro variants with the benchmark's own
evaluate_adapter()/score_file(), without editing eval_officedocbench.py.

Usage: python run_omnidoc.py [omnidoc|omnidoc-enhanced ...] [--results-dir DIR]
Writes DIR/<variant>/results.json (same format as the canonical results) and
DIR/<variant>/raw_outputs.jsonl (OmniDoc's raw Markdown per file).
"""
import argparse, hashlib, json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import eval_officedocbench as ev  # noqa: E402
from adapters.omnidoc_adapter import OmniDocAdapter, OmniDocEnhancedAdapter  # noqa: E402

VARIANTS = {"omnidoc": OmniDocAdapter, "omnidoc-enhanced": OmniDocEnhancedAdapter}

ap = argparse.ArgumentParser()
ap.add_argument("variants", nargs="*", default=list(VARIANTS))
ap.add_argument("--results-dir", type=Path, default=HERE / "results_local")
args = ap.parse_args()

manifest = json.loads((HERE / "corpus.json").read_text())
gt_files = [ev.GT_DIR / (n + ".json") for n in manifest["files"]]
for v in args.variants:
    adapter = VARIANTS[v]()
    ev.ADAPTER_HASH = hashlib.sha256(
        (HERE / "adapters/omnidoc_adapter.py").read_bytes()
        + (HERE / "adapters/structure.py").read_bytes()
        + (HERE / "adapters/markitdown_adapter.py").read_bytes()
        + (HERE / "adapters/omnidoc_worker.py").read_bytes()
    ).hexdigest()
    print(f"Evaluating {adapter.name()} {adapter.version()}", file=sys.stderr, flush=True)
    result = ev.evaluate_adapter(adapter, gt_files, None, use_golden=False)
    dest = args.results_dir / v
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    with open(dest / "raw_outputs.jsonl", "w") as f:
        for name, rec in adapter.last_raw.items():
            f.write(json.dumps({"file": name, **rec}, ensure_ascii=False) + "\n")
    print(f"wrote {dest/'results.json'}", file=sys.stderr)
