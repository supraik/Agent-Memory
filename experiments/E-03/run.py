"""Run uvicorn on a SelectorEventLoop (needed by psycopg async on Windows). Usage: MODE=A python run.py PORT"""
import asyncio, sys, os, uvicorn
from app import app
port = int(sys.argv[1])
open(f"pid_{port}.txt", "w").write(str(os.getpid()))
cfg = uvicorn.Config(app, port=port, log_level="warning", loop="none")
loop = asyncio.SelectorEventLoop()
loop.run_until_complete(uvicorn.Server(cfg).serve())
