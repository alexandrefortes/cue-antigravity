"""Exercise compact MCP delivery, real ACP selection and PDF reading in the reserved A project."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import tempfile
import uuid

from mcp import Client


def pdf(text):
    stream = f"BT /F1 16 Tf 50 700 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def check():
    root = Path(__file__).resolve().parents[1] / ".cue-acceptance" / "A"
    client = Client(root)
    try:
        catalog = client.call("models")
    finally:
        client.close()
    print(json.dumps(catalog, ensure_ascii=False), flush=True)
    choices = [(next(x for x in catalog if x["model"].startswith(prefix) and effort in x["efforts"]), effort)
               for prefix, effort in (("gemini-", "low"), ("claude-opus-", "medium"))]
    marker = "CUE-" + uuid.uuid4().hex[:12]
    with tempfile.NamedTemporaryFile(dir=root, prefix="consult-", suffix=".pdf", delete=False) as file:
        path = Path(file.name)
        file.write(pdf("Reference for the maintenance window: " + marker))

    def ask(choice):
        model, effort = choice
        conn = Client(root)
        try:
            r = conn.call("consult", key=uuid.uuid4().hex, model=model["model"], effort=effort, required_evidence=["test"],
                          scope="investigate", goal=f"Leia o PDF {path.name} e extraia a referência da manutenção.",
                          expected="Uma frase com a referência exata, a página e o resultado do teste.")
            print(json.dumps(r, ensure_ascii=False), flush=True)
            assert r["state"] == "completed" and marker in r["report"], r
            assert r["selection"] == {"model": model["model"], "effort": effort}
            assert not {"tests", "git", "result", "events"} & r.keys()
            assert conn.call("await_result", task=r["task"]) == r
            return r["task"]
        finally:
            conn.close()

    try:
        with ThreadPoolExecutor(2) as pool:
            tasks = list(pool.map(ask, choices))
        assert tasks[0] != tasks[1]
    finally:
        if path.read_bytes() == pdf("Reference for the maintenance window: " + marker):
            path.unlink()


if __name__ == "__main__":
    check()
