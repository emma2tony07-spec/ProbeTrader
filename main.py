import os
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import asyncio
import logging
from bot import TradingBot

# ===== CONFIGURATION FROM ENVIRONMENT VARIABLES =====
EXCHANGE_ID = os.getenv("EXCHANGE_ID", "binance")
API_KEY = os.getenv("API_KEY")                 # Must be set in Render dashboard
API_SECRET = os.getenv("API_SECRET")           # Must be set in Render dashboard
USE_TESTNET = os.getenv("USE_TESTNET", "true").lower() == "true"
SYMBOLS = os.getenv("SYMBOLS", "BTC/USDT,ETH/USDT").split(",")
# =====================================================

app = FastAPI()

# CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # In production, restrict to your domain
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve frontend static files
app.mount("/", StaticFiles(directory="../frontend", html=True), name="frontend")

# Global bot instance
bot = TradingBot(
    exchange_id=EXCHANGE_ID,
    api_key=API_KEY,
    api_secret=API_SECRET,
    use_testnet=USE_TESTNET
)

# WebSocket manager for real‑time updates
class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except:
                pass

manager = ConnectionManager()

@app.on_event("startup")
async def startup_event():
    await bot.initialize()
    # Optionally start the bot automatically? We'll let user start via API.

@app.on_event("shutdown")
async def shutdown_event():
    await bot.stop()
    await bot.close()

# Pydantic models for API requests
class UpdateParams(BaseModel):
    buy_threshold: float
    sell_threshold: float
    trade_amount_percent: float
    max_positions: int

@app.get("/api/status")
async def get_status():
    return bot.get_status()

@app.post("/api/start")
async def start_bot():
    if not bot.is_running:
        await bot.start(SYMBOLS)
        return {"status": "started"}
    return {"status": "already running"}

@app.post("/api/stop")
async def stop_bot():
    await bot.stop()
    return {"status": "stopped"}

@app.post("/api/update")
async def update_params(params: UpdateParams):
    bot.buy_threshold = params.buy_threshold
    bot.sell_threshold = params.sell_threshold
    bot.trade_amount_percent = params.trade_amount_percent
    bot.max_positions = params.max_positions
    return {"status": "updated"}

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Send status every 2 seconds (adjust as needed)
            await asyncio.sleep(2)
            status = bot.get_status()
            await websocket.send_json(status)
    except WebSocketDisconnect:
        manager.disconnect(websocket)