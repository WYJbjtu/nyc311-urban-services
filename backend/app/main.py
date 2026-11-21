from fastapi import FastAPI

app = FastAPI(title="NYC 311 Urban Services")


@app.get("/health")
def health() -> dict[str, str]:
    """Process liveness only; do not require a database for this endpoint."""
    return {"status": "ok"}
