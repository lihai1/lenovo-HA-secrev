"""Generate sample-run artifacts from the scripted transcripts (FakeProvider).

These samples exercise the full pipeline deterministically. They are NOT real-model
runs; samples/assignment-flask.* holds the current live sample. Rewrite only known
outputs and keep any unrelated files in the sample directories.

Usage: uv run python scripts/make_samples.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from secrev.config import RunConfig
from secrev.orchestrator import Orchestrator
from secrev.providers.fake import FakeProvider
from tests.test_integration import load_script

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "repos"
SAMPLES = ROOT / "samples"


def main() -> int:
    for name in ("vuln-flask-app", "node-express-api", "boring-lib", "adversarial-repo"):
        out_dir = SAMPLES / f"scripted-{name}"
        out_dir.mkdir(parents=True, exist_ok=True)
        cfg = RunConfig(
            workspace=FIXTURES / name,
            out=out_dir / "report.md",
            budget=10.0,
            model="fake-scripted",
            base_url="http://unused/v1",
            api_key=None,
            max_iterations=30,
            max_wall_seconds=60,
            max_tokens=2048,
            price_in_per_mtok=0.0,
            price_out_per_mtok=0.0,
            context_tokens=32768,
        )
        orch = Orchestrator(cfg, provider=FakeProvider(load_script(name)))
        result = orch.run()
        cost_line = (
            f"provider: fake-scripted (deterministic pipeline demo, not a real-model run) | "
            f"outcome: {result.outcome} | cost: $0.00 | iterations: {result.report.run_metadata.iterations}"
        )
        (out_dir / "COST.txt").write_text(cost_line + "\n", encoding="utf-8")
        print(f"{name}: outcome={result.outcome} -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
