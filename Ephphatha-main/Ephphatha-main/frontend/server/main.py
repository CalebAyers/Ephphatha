from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
import uvicorn, json

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
def health():
    return {"ok": True}

@app.websocket("/ws/stream")
async def ws_stream(ws: WebSocket):
    await ws.accept()
    total = 0
    try:
        # Send a hello so the UI shows "open"
        await ws.send_text(json.dumps({"status": "connected"}))
        while True:
            # Expect binary audio frames (arraybuffer)
            data = await ws.receive_bytes()
            total += len(data)
            # Periodically send a status update
            if total % (256*1024) < 8192:
                await ws.send_text(json.dumps({"status": f"bytes_received={total}"}))
            # If you generate an MP4, send: await ws.send_text(json.dumps({"avatarUrl": "<http-or-relative-url-to-mp4>"}))
    except WebSocketDisconnect:
        pass

if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
