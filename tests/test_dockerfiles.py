"""Phase 10: every source a Dockerfile copies out of the build context must exist in a clean
checkout. Hosted CI builds from git, where an empty or untracked folder does not exist (run
46432968788: `"/app/public": not found`), so a working local build proves nothing."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Paths the build stage generates itself, so git never holds them.
GENERATED = (".next/",)


def tracked(path: str) -> bool:
    out = subprocess.run(
        ["git", "ls-files", "--", path], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return bool(out.stdout.strip())


@pytest.mark.skipif(
    shutil.which("git") is None or not (ROOT / ".git").exists(), reason="needs a git checkout"
)
def test_web_image_copies_only_tracked_or_generated_paths() -> None:
    dockerfile = (ROOT / "deploy" / "web.Dockerfile").read_text(encoding="utf-8")
    sources = re.findall(r"^COPY --from=build\s+(?:--\S+\s+)*/app/(\S+)", dockerfile, re.M)
    assert sources, "no COPY --from=build lines found"
    for src in sources:
        if src.startswith(GENERATED):
            continue
        assert tracked(f"web/{src}"), f"web.Dockerfile copies web/{src}, which git does not track"
