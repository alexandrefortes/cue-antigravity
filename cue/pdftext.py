"""Runs only inside the unprivileged, offline PDF reader container."""
import json
from pathlib import Path
import re
import subprocess
import sys


def extract(start):
    src = Path("/tmp/source.pdf")
    src.write_bytes(sys.stdin.buffer.read(2 * 1024 * 1024 + 1))
    info = subprocess.check_output(["pdfinfo", str(src)], stderr=subprocess.DEVNULL)
    total = int(re.search(rb"^Pages:\s+(\d+)", info, re.M)[1])
    if not 1 <= start <= total:
        raise ValueError("Página fora do PDF")
    pages = []
    used = 0
    for page in range(start, min(total, start + 4) + 1):
        out = Path("/tmp/page.txt")
        subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(page), "-l", str(page),
                        str(src), str(out)], check=True, stderr=subprocess.DEVNULL)
        if out.stat().st_size > 64000:
            raise ValueError(f"Página {page} excede o limite de texto")
        text = out.read_text(encoding="utf8").strip()
        if pages and used + len(text) > 58000:
            break
        pages.append({"page": page, "text": text})
        used += len(text)
    end = pages[-1]["page"]
    return {"pages": pages, "total": total, "next_page": end + 1 if end < total else None}


if __name__ == "__main__":
    try:
        print(json.dumps(extract(int(sys.argv[1])), ensure_ascii=False))
    except (ValueError, OSError, TypeError, subprocess.SubprocessError):
        sys.exit("Não foi possível extrair esta página do PDF")
