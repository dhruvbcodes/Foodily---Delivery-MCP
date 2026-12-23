from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from twiggy.api.routes import router
from twiggy.errors import TwiggyError

app = FastAPI(title="Twiggy", version="0.1.0", description="Twiggy commerce API, MCP server and Genie agent")


@app.exception_handler(TwiggyError)
async def twiggy_error(_: Request, exc: TwiggyError):
    return JSONResponse(exc.to_dict(), status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
    return JSONResponse(
        {"error": {"code": "VALIDATION_ERROR", "message": "Invalid request.", "details": errors}},
        status_code=422,
    )


@app.get("/health")
def health():
    return {"ok": True}


app.include_router(router)
