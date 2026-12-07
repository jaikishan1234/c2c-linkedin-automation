from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI

from database.connection import init_db
from routes.analytics import router as analytics_router
from routes.candidates import router as candidates_router
from routes.leads import router as leads_router
from routes.outreach import router as outreach_router
from routes.pipeline import router as pipeline_router
from routes.resumes import router as resumes_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite tables automatically when the application starts."""
    init_db()
    yield


app = FastAPI(
    title="C2C LinkedIn Automation API",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(analytics_router, prefix="/api/analytics", tags=["analytics"])
app.include_router(candidates_router, prefix="/api/candidates", tags=["candidates"])
app.include_router(leads_router, prefix="/api/leads", tags=["leads"])
app.include_router(pipeline_router, prefix="/api/pipeline", tags=["pipeline"])
app.include_router(outreach_router, prefix="/api/outreach", tags=["outreach"])
app.include_router(resumes_router, prefix="/api/resumes", tags=["resumes"])


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
