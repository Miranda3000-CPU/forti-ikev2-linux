"""Small process and filesystem helpers used only inside the Linux container."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile


def private_write(path: Path, content: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Arquivo de estado não pode ser um link simbólico.")
    descriptor, temporary = tempfile.mkstemp(prefix=".vpn-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CommandError(RuntimeError):
    """Never include arguments or subprocess output: they can contain credentials."""


def run(argv: list[str], *, input_text: str | None = None, timeout: float = 15,
        check: bool = True) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(argv, input=input_text, capture_output=True,
                                text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CommandError(f"Falha ao executar {Path(argv[0]).name} no container.") from exc
    if check and result.returncode:
        raise CommandError(f"{Path(argv[0]).name} encerrou com código {result.returncode}.")
    return result
