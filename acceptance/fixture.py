"""Prepare A and B under the ignored acceptance directory, with distinct local edits."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from setup_cue import identity
from cue.names import container_name


def prepare(label, parent=ROOT / ".cue-acceptance"):
    root = parent / label
    root.mkdir(parents=True, exist_ok=False)

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Cue Fixture",
                "-c",
                "user.email=fixture@invalid",
                "-c",
                "core.hooksPath=" + str(root / ".no-hooks"),
                *args,
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )

    git("init", "-b", "main")
    (root / ".gitignore").write_text(".cache/\n.cue-plugin/\n.codex/\n.agents/\n")
    (root / "target.py").write_text("def answer():\n    return 42\n")
    (root / "test_target.py").write_text(
        "from pathlib import Path\nfrom target import answer\nPath('.cache').mkdir(exist_ok=True)\nassert answer() == 42, f'expected 42, got {answer()}'\n"
    )
    git("add", ".")
    git("commit", "-m", "synthetic acceptance fixture")
    (root / "target.py").write_text(
        "def answer():\n    return " + ("17" if label == "A" else "23") + "\n"
    )
    (root / "local-note.txt").write_text("workspace " + label + "\n")
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--network",
            "none",
            "--name",
            container_name(root, identity(root), "demo"),
            "--volume",
            str(root) + ":/project",
            "--workdir",
            "/project",
            "--entrypoint",
            "sleep",
            "cue-service:local",
            "infinity",
        ],
        check=True,
    )
    return root


if __name__ == "__main__":
    for label in ("A", "B"):
        print(prepare(label))
