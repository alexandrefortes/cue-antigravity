"""Docker display names. Ownership stays tied to the full project identity."""
import re
import unicodedata


def container_name(root, project, role):
    # Docker Desktop can report either Windows or Linux paths to the Linux service.
    folder = str(root).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    ascii_name = unicodedata.normalize("NFKD", folder).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:48].rstrip("-")
    return f"cue-{slug or 'projeto'}-{role}-{project}"
