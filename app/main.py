from fastapi import FastAPI

app = FastAPI(title="Night Watch")


@app.get("/health")
async def health():
    return {"status": "ok"}
