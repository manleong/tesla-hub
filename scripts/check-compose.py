"""Static check of docker-compose.yml for machines without Docker (needs PyYAML).

Checks: the YAML parses; every service's build context and Dockerfile exist; each COPY source in
the Dockerfile exists in the context and is not excluded by .dockerignore; every ${VAR} the
compose file uses is documented in .env.example (a commented-out `# VAR=` line counts); no `cpus:` key (Synology kernels refuse it).
It does not replace `docker compose config` or a real `docker build`.

    python scripts/check-compose.py
"""
import fnmatch
import pathlib
import re
import sys

try:
    import yaml
except ImportError:
    sys.exit("check-compose: PyYAML is missing (pip install pyyaml)")

ROOT = pathlib.Path(__file__).resolve().parents[1]
errors, notes = [], []
text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
doc = yaml.safe_load(text)
services = doc.get("services") or {}
if not services:
    errors.append("no services")

env_keys = set(re.findall(r"^(?:# ?)?([A-Z_][A-Z0-9_]*)=",   # a commented-out line documents an optional setting
                         (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
used = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", text))
for v in sorted(used - env_keys):
    errors.append("${%s} is used in docker-compose.yml but not documented in .env.example" % v)
if re.search(r"^\s*cpus\s*:", text, re.M):
    errors.append("`cpus:` is set; Synology DSM refuses it (NanoCPUs)")


def interp(s):
    """${VAR:-default} -> default (what a fresh .env.example gives for empty values)."""
    return re.sub(r"\$\{[A-Z_][A-Z0-9_]*(?::-([^}]*))?\}", lambda m: m.group(1) or "", str(s))


for name, svc in services.items():
    build = svc.get("build")
    if not build:
        notes.append("%s: no build (image only)" % name)
        continue
    ctx = ROOT / (build if isinstance(build, str) else build.get("context", "."))
    dockerfile = ctx / ("Dockerfile" if isinstance(build, str) else build.get("dockerfile", "Dockerfile"))
    if not ctx.is_dir():
        errors.append("%s: build context %s is missing" % (name, ctx.relative_to(ROOT)))
        continue
    if not dockerfile.is_file():
        errors.append("%s: %s is missing" % (name, dockerfile.relative_to(ROOT)))
        continue
    ignore = []
    di = ctx / ".dockerignore"
    if di.is_file():
        ignore = [l.strip().rstrip("/") for l in di.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*(COPY|ADD)\s+(.*)", line, re.I)
        if not m:
            continue
        parts = [p for p in m.group(2).split() if not p.startswith("--")]
        for src in parts[:-1]:
            if not (ctx / src).exists():
                errors.append("%s: COPY source %s not found in %s" % (name, src, ctx.relative_to(ROOT)))
            elif any(fnmatch.fnmatch(src, pat) for pat in ignore):
                errors.append("%s: COPY source %s is excluded by .dockerignore" % (name, src))
    for vol in svc.get("volumes") or []:
        host = interp(vol).split(":")[0]
        notes.append("%s: volume %s -> %s" % (name, host, ":".join(interp(vol).split(":")[1:])))
    for p in svc.get("ports") or []:
        notes.append("%s: port %s" % (name, interp(p)))
    notes.append("%s: build %s OK (%s)" % (name, ctx.relative_to(ROOT).as_posix(), dockerfile.name))

for n in notes:
    print("  " + n)
for e in errors:
    print("  ERROR " + e)
print("check-compose: %s" % ("FAILED" if errors else "OK"))
sys.exit(1 if errors else 0)
