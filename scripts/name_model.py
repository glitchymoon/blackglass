# /// script
# requires-python = "==3.12.*"
# dependencies = [
#     "gliner==0.2.31",
#     "huggingface-hub==2.8.0",
#     "onnx==1.24.0",
#     "onnxruntime==1.32.0",
#     "onnxscript==0.7.2",
# ]
# ///
"""Download the name model once and turn it into the two files a vault needs.

Usage: `just name-model`. This needs the internet and about 2 GB of disk while it runs. Vaults never
do: they read the finished files from `VAULT_NAMES_MODEL_FOLDER`.
"""

# These packages are only in the environment that uv makes for this script.
# pyright: reportMissingImports=false, reportMissingTypeStubs=false
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Final

# The runtime reports its use to Microsoft unless this is set before it is imported.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

from gliner import GLiNER
from huggingface_hub import snapshot_download
from onnxruntime.quantization import (
    QuantType,
    quantize_dynamic,
)

# Apache-2.0. The revision fixes every byte of the download.
MODEL: Final = "gliner-community/gliner_small-v2.5"
REVISION: Final = "f227d3cd637bd4e6757ae143935316d062393341"
# GLiNER reads its encoder's settings from this model. Only its small JSON files are needed.
ENCODER: Final = "microsoft/deberta-v3-small"


def main() -> None:
    target = Path(sys.argv[1]).expanduser()
    if target.exists():
        raise SystemExit(f"{target} already exists. Delete it to build the model again.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        source = snapshot_download(
            MODEL,
            revision=REVISION,
            local_dir=Path(folder) / "source",
            allow_patterns=["*.json", "spm.model", "pytorch_model.bin"],
        )
        # Into the shared cache, where loading looks for it. Without it a new computer fails.
        snapshot_download(ENCODER, allow_patterns=["*.json"])
        model = GLiNER.from_pretrained(source, local_files_only=True)
        model.export_to_onnx(Path(folder) / "full")
        finished = Path(folder) / "finished"
        finished.mkdir()
        # Only the word table, which is most of the file. Rounding the arithmetic as well would
        # find other names on other processors.
        quantize_dynamic(
            Path(folder) / "full" / "model.onnx",
            finished / "model.onnx",
            op_types_to_quantize=["Gather"],
            weight_type=QuantType.QInt8,
        )
        shutil.copy(Path(source) / "spm.model", finished / "tokenizer.model")
        # Last, so that a stopped run never leaves half a model where a vault would look.
        finished.rename(target)
    print(f"Ready: {target}")


if __name__ == "__main__":
    main()
