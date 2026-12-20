import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from .api import router
from .security import secret_key
from .seed import seed

def _find_index() -> Path:
    """index.html fica na raiz do repositório; com Root Directory = api (Vercel) só existe a cópia api/index.html."""
    here = Path(__file__).resolve()
    for folder in (os.environ.get("STATIC_DIR"), here.parents[2], here.parents[1]):
        if folder and (Path(folder) / "index.html").is_file():
            return Path(folder) / "index.html"
    return here.parents[2] / "index.html"


INDEX_HTML = _find_index()

SECURITY_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Strict-Transport-Security": "max-age=31536000",
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    secret_key()  # em produção sem SECRET_KEY o app não sobe (em vez de subir e devolver 500 no primeiro login)
    seed()
    yield


app = FastAPI(title="VitaSchedule API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)


@app.middleware("http")
async def guard(request: Request, call_next):
    # Defesa extra contra CSRF (além do cookie SameSite=Strict): mutações exigem este cabeçalho,
    # que um formulário HTML de outro site não consegue enviar.
    if request.url.path.startswith("/api") and request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("x-requested-with") != "vitaschedule":
            return JSONResponse({"detail": "Requisição inválida."}, status_code=403)
    response = await call_next(request)
    for k, val in SECURITY_HEADERS.items():
        response.headers.setdefault(k, val)
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)  # HEAD: hosting health checks probe with it
def index():
    # no-cache = sempre revalida (ETag): sem isso o navegador pode guardar a página por dias depois de um deploy.
    return FileResponse(INDEX_HTML, media_type="text/html", headers={"Cache-Control": "no-cache"})
