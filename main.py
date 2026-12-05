from fastapi import FastAPI

from routes.leads import router as leads_router
from routes.outreach import router as outreach_router

app = FastAPI(
    title="C2C LinkedIn Automation API",
    version="0.1.0",
)

app.include_router(leads_router, prefix="/leads", tags=["leads"])
app.include_router(outreach_router, prefix="/outreach", tags=["outreach"])


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}
