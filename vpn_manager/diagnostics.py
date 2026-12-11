"""Export only selected, redacted application state; never raw secrets/files."""

import io
import json
import platform
import zipfile

from . import __version__
from .profiles import scrub_secrets


def build_diagnostics(config: dict, status: dict, lines: list[str], secrets=()) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        files = {
            "resumo.json": json.dumps({"version": __version__, "platform": platform.platform(),
                                       "status": status}, ensure_ascii=False, indent=2),
            "config-redigido.json": json.dumps(config, ensure_ascii=False, indent=2),
            "app.log": "\n".join(lines),
        }
        for name, content in files.items():
            bundle.writestr(name, scrub_secrets(content, secrets))
    return buffer.getvalue()
