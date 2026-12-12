from pathlib import Path


ROOT = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/afterring/app.css": ("assets/app.css", "text/css"),
    "/afterring/boot.js": ("assets/boot.js", "text/javascript"),
    "/afterring/api.js": ("assets/api.js", "text/javascript"),
    "/afterring/window.js": ("assets/window.js", "text/javascript"),
    "/afterring/parallel.js": ("assets/parallel.js", "text/javascript"),
    "/afterring/console.js": ("assets/console.js", "text/javascript"),
}


def asset(path):
    entry = ASSETS.get(path)
    if entry:
        name, mime = entry
        return (ROOT / name).read_bytes(), mime + "; charset=utf-8"
    return None
