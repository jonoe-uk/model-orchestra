"""Let tools take file paths instead of Claude pasting file contents into the call.

Files are only read inside allowed folders:
    MODEL_ORCHESTRA_ALLOWED_DIRS   folders separated by os.pathsep (":" on macOS/Linux)
    default                        the server's working directory (your project)
Secret-looking files (.env, keys, .ssh, credentials...) are always refused.
On a remote (HTTP) server, file access is off unless MODEL_ORCHESTRA_ALLOWED_DIRS is set.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

REMOTE = False  # set by the HTTP entry point

SENSITIVE = re.compile(
    r"^(\.env(\..+)?|\.ssh|\.aws|\.gnupg|\.kube|\.docker|\.netrc|\.npmrc|\.pypirc|\.git-credentials"
    r"|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|.+\.(pem|key|p12|pfx|keystore|jks)"
    r"|credentials(\..+)?|secrets?(\..+)?|.*service[-_]?account.*\.json)$",
    re.IGNORECASE,
)


class FileAccessError(RuntimeError):
    pass


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def allowed_roots() -> list[Path]:
    raw = os.environ.get("MODEL_ORCHESTRA_ALLOWED_DIRS", "").strip()
    if raw:
        return [Path(p).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]
    if REMOTE:
        return []
    cwd = Path.cwd().resolve()
    # Some clients (e.g. Claude Desktop) start servers in / or the home folder:
    # never treat a whole disk or home folder as the default.
    if cwd == cwd.parent or cwd == Path.home().resolve():
        return []
    return [cwd]


def resolve(path: str, *, must_exist: bool = True) -> Path:
    roots = allowed_roots()
    if not roots:
        raise FileAccessError(
            "File access is disabled here: no project folder is known. Set MODEL_ORCHESTRA_ALLOWED_DIRS "
            "to the folder(s) this server may read, or pass the content in the prompt."
        )
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = roots[0] / p
    real = p.resolve()
    root = next((r for r in roots if real == r or r in real.parents), None)
    if root is None:
        raise FileAccessError(
            f"'{path}' is outside the allowed folders ({', '.join(map(str, roots))}). "
            "Set MODEL_ORCHESTRA_ALLOWED_DIRS to allow more."
        )
    for part in real.relative_to(root).parts:
        if SENSITIVE.match(part):
            raise FileAccessError(f"Refusing to read '{path}': it looks like a secrets file.")
    if must_exist and not real.is_file():
        raise FileAccessError(f"File not found: {path}")
    return real


def read_text(path: str) -> tuple[Path, str]:
    real = resolve(path)
    max_bytes = _int_env("MODEL_ORCHESTRA_MAX_FILE_KB", 512) * 1024
    size = real.stat().st_size
    if size > max_bytes:
        raise FileAccessError(
            f"{path} is {size // 1024} KB, over the {max_bytes // 1024} KB limit "
            "(MODEL_ORCHESTRA_MAX_FILE_KB). Split it or raise the limit."
        )
    data = real.read_bytes()
    if b"\x00" in data[:8192]:
        raise FileAccessError(f"{path} looks like a binary file; only text files can be sent.")
    return real, data.decode("utf-8", errors="replace")


def attach(prompt: str, paths: list[str] | None) -> str:
    """Return the prompt with the files' contents placed before it."""
    if not paths:
        return prompt
    total_cap = _int_env("MODEL_ORCHESTRA_MAX_TOTAL_KB", 2048) * 1024
    blocks, total = [], 0
    for path in paths:
        real, text = read_text(path)
        total += len(text.encode())
        if total > total_cap:
            raise FileAccessError(f"input_files together exceed {total_cap // 1024} KB (MODEL_ORCHESTRA_MAX_TOTAL_KB).")
        blocks.append(f'<file path="{real.name}">\n{text}\n</file>')
    return "\n\n".join(blocks) + "\n\n" + prompt
