# From https://github.com/n-IA-hane/esphome-audio-stack
# If my work has helped you, please consider a donation.
# Your support helps me maintain this project and build new ones.
# https://github.com/sponsors/n-IA-hane

"""Pack only the chosen registry model, without writing into ESP-SR."""
import runpy
import shutil
import sys
import tempfile
from pathlib import Path


def main(root: Path, model: str, output: Path) -> None:
    if model not in ("nsnet2", "nsnet3"):
        raise ValueError(model)
    pack = runpy.run_path(str(root / "pack_model.py"))["pack_models"]
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        shutil.copytree(root / "nsnet_model" / model, Path(temp) / model)
        pack(temp, str(output.resolve()))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
