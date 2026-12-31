"""Render PostHog's compiled Django template once, leaving identity to Blood."""
import json
import shutil
import sys
from hashlib import sha256
from pathlib import Path

from django.template import Context, Engine, Library
from django.utils.html import json_script

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parents[1]
BRAND = ROOT / "brand"
PIN = (ROOT / "verify/posthog.rev").read_text().strip()


def render(source: Path, compiled: str, *, deferred: bool = False) -> str:
    engine = Engine(dirs=[source / "posthog/templates"])
    filters = Library()
    # PostHog's page_json_script wraps this filter with an encoder for model objects.
    # This build only renders ordinary JSON values.
    filters.filter("page_json_script", json_script)
    engine.template_builtins.append(filters)
    context = Context(
        {
            "page_title": "DashHog",
            "git_rev": PIN,
            "posthog_app_context": {"deferred": True} if deferred else "__DASHHOG_APP_CONTEXT__",
            "opt_out_capture": True,
        },
        use_l10n=False,
    )
    head = '{% include "head.html" %}'
    if compiled.count(head) != 1:
        raise ValueError("Check upstream head inclusion before packaging")
    # Use PostHog's existing JSON script and loader. Blood fills this value at request time.
    compiled = compiled.replace(head, head + '\n<link rel="stylesheet" href="/static/dashhog/brand.css">')
    html = engine.from_string(compiled).render(context)
    if html.count('"__DASHHOG_APP_CONTEXT__"') != (0 if deferred else 1):
        raise ValueError("Check upstream app context template before packaging")
    if ("window.POSTHOG_APP_CONTEXT_REQUEST =" in html) != deferred:
        raise ValueError("Check upstream deferred app context loader before packaging")
    return (
        html.replace('content="PostHog"', 'content="DashHog"')
        .replace("/static/icons/favicon.ico", "/static/dashhog/icon.svg")
        .replace('color="#F54E00"', 'color="#300829"')
    )


def branding(static: Path) -> None:
    target = static / "dashhog"
    target.mkdir()
    shutil.copyfile(TOOLS / "brand.css", target / "brand.css")
    for name in ("dashhog.svg", "mark.svg", "icon.svg", "icon.png"):
        shutil.copyfile(BRAND / name, target / name)
    logo = (BRAND / "dashhog.svg").read_text()
    (target / "dashhog-dark.svg").write_text(logo.replace('<g fill="#300829"', '<g fill="#FFF2D6"'))
    for name in ("favicon-16x16.png", "favicon-32x32.png", "apple-touch-icon.png", "posthog-128x128.png"):
        shutil.copyfile(BRAND / "icon.png", static / "icons" / name)
    shutil.copyfile(BRAND / "icon.svg", static / "icons/safari-pinned-tab.svg")
    shutil.copyfile(BRAND / "mark.svg", static / "posthog-icon.svg")
    for ext in ("svg", "png"):
        shutil.copyfile(BRAND / f"dashhog.{ext}", static / f"posthog-logo.{ext}")
    manifest = static / "site.webmanifest"
    data = json.loads(manifest.read_text())
    data.update(name="DashHog", short_name="DashHog", theme_color="#300829", background_color="#FFF2D6")
    data["icons"] = [{"src": "/static/dashhog/icon.svg", "sizes": "any", "type": "image/svg+xml"}]
    manifest.write_text(json.dumps(data, indent=2) + "\n")


def package(source: Path, out: Path) -> None:
    app = source / "frontend"
    dist = app / "dist"
    meta = app / "posthog-app-esbuild-meta.json"
    inputs = json.loads(meta.read_text())["inputs"]
    if "src/index.tsx" not in inputs:
        raise ValueError("Missing PostHog app entrypoint")
    if (source / "ee").exists():
        raise ValueError("Unexpected enterprise directory in build inputs")
    compiled = (dist / "index.html").read_text()
    html = render(source, compiled)
    if "window.ESBUILD_LOAD_SCRIPT(" not in html or not (dist / "index.js").is_file():
        raise ValueError("Missing upstream production bundle")
    out.mkdir()
    static = out / "static"
    shutil.copytree(dist, static, ignore=shutil.ignore_patterns("*.map", "*.html"))
    branding(static)
    # No local code may change upstream JavaScript, including lazy chunks and workers.
    for bundle in dist.rglob("*"):
        if bundle.suffix in {".js", ".mjs", ".cjs", ".wasm"} and bundle.is_file():
            if sha256(bundle.read_bytes()).digest() != sha256((static / bundle.relative_to(dist)).read_bytes()).digest():
                raise ValueError(f"Upstream executable changed: {bundle}")
    (out / "index.html").write_text(html)
    (out / "standalone.html").write_text(render(source, compiled, deferred=True))
    (out / "POSTHOG_REVISION").write_text(PIN + "\n")
    shutil.copyfile(source / "LICENSE", static / "LICENSE.posthog")
    shutil.copyfile(source / "packages/quill/LICENSE", static / "LICENSE.quill")
    # Keep the original module graph for dependency and license review off the web root.
    with (out / "build-inputs.txt").open("w") as inventory:
        for path in sorted(app.glob("*-esbuild-meta.json")):
            for name in sorted(json.loads(path.read_text())["inputs"]):
                inventory.write(f"{path.name}\t{name}\n")
    with (out / "SHA256SUMS").open("w") as checksums:
        for path in sorted(out.rglob("*")):
            if path.is_file() and path.name != "SHA256SUMS":
                checksums.write(f"{sha256(path.read_bytes()).hexdigest()}  {path.relative_to(out)}\n")


if __name__ == "__main__":
    package(Path(sys.argv[1]), Path(sys.argv[2]))
