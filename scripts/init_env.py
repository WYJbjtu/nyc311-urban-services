"""Create the local Compose environment once, without logging or replacing secrets."""

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    content = template.replace("REPLACE_WITH_RANDOM_LOCAL_SECRET", secrets.token_hex(32))
    try:
        fd = os.open(ROOT / ".env", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        print("Keeping existing .env")
        return
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    print("Created local .env")


if __name__ == "__main__":
    main()
