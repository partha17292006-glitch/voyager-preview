"""Copy reviewed runtime files into the separate preview checkout. Never push or delete."""
from pathlib import Path
import re
import shutil
import subprocess

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "output" / "render-upload"


def manifest():
    files = {Path(name) for name in ("main.py", "itinerary_pdf.py", "requirements.txt",
             "data/airports.json", "data/cities.json", "data/rail_hubs.json", "data/air_routes.json", "data/world_airports.json", "data/README.md", "docs/DEPLOY_RENDER.md",
             "docs/VOYAGER_5.md")}
    for directory in ("agents", "config", "core", "finders", "memory", "prompts", "providers", "schemas", "tools", "travel",
                      "trip_agent", "trips", "assistant", "voyager"):
        files.update(p.relative_to(ROOT) for p in (ROOT / directory).rglob("*.py"))
    files.update(p.relative_to(ROOT) for p in (ROOT / "memory/migrations").glob("*.sql"))
    files.update(p.relative_to(ROOT) for p in (ROOT / "web").rglob("*") if p.is_file() and
                 (p.suffix in {".html", ".css", ".js", ".webp", ".png", ".md", ".woff2", ".svg"} or p.name=="LICENSE"))
    return sorted(files)


def main():
    if DEST.resolve()!=DEST or not (DEST/".git").is_dir():
        raise SystemExit("Expected the separate output/render-upload checkout.")
    git = ["git", "-C", str(DEST)]
    if subprocess.check_output([*git,"status","--porcelain"]).strip():
        raise SystemExit("Review the pending changes in the preview checkout first.")
    secrets = [v.encode() for k,v in dotenv_values(ROOT/".env").items() if v and len(v)>7
               and k.endswith(("_KEY","_TOKEN","_PASSWORD","_SECRET","_CODE","_URL"))]
    files = manifest()
    for file in files:
        if (any(p.startswith(".") for p in file.parts) or (DEST/file).resolve()!=DEST/file
                or (ROOT/file).resolve()!=ROOT/file):
            raise SystemExit(f"Unexpected path {file}")
        data=(ROOT/file).read_bytes()
        if any(s in data for s in secrets) or re.search(rb"(?:gsk_|sk-proj-|tvly-|ghp_)[A-Za-z0-9_-]{20,}",data):
            raise SystemExit(f"Possible secret in {file}")
    for file in files:
        (DEST/file).parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/file,DEST/file)
    print(f"Checked and copied {len(files)} files. Review git status before committing.")
    extras=set(subprocess.check_output([*git,"ls-files"],text=True).splitlines())-{
        p.as_posix() for p in files}-{".gitignore","README.md"}
    if extras:
        print("Review obsolete or separately maintained files:",sorted(extras))


if __name__=="__main__":
    main()
