"""Derive an image reference from the exact public build context and pinned base."""
import hashlib
from pathlib import Path
import sys


def image_tag(context, base):
    digest = hashlib.sha256(base.encode())
    for file in sorted(context.rglob("*")):
        if file.is_file():
            digest.update(str(file.relative_to(context)).encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


if __name__ == "__main__":
    print(image_tag(Path(sys.argv[1]), sys.argv[2]))
