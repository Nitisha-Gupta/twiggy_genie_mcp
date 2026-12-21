from fastapi import FastAPI

app = FastAPI(title="Twiggy Commerce API")

@app.get("/health")
def health():
    return {"status": "ok"}