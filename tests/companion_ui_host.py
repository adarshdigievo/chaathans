"""Disposable loopback host for the paired-phone Playwright test."""

import asyncio
import socket
import sys
from pathlib import Path

import uvicorn

from chaathans.api import create_app
from chaathans.paths import digest


class SteerableFixture:
    def providers(self):
        return [{"id":"fixture","available":True,"name":"Fixture"}]

    async def run_agent(self, *, emit, cancel, on_steer_ready, **kwargs):
        async def steer(_text):
            return True
        await on_steer_ready(steer)
        await emit({"type":"session","session_id":"fixture","steering":True})
        await emit({"type":"experiment_edit","path":"choice.txt","base_sha256":digest(b"before\n"),"content":"reviewed phone edit\n"})
        await emit({"type":"evidence","kind":"check","title":"Fixture output","content":"visible exact check"})
        while not cancel.is_set():
            await asyncio.sleep(.05)
        return {"text":"Stopped","session_id":"fixture"}


async def serve():
    app=create_app(Path(sys.argv[1]),token="companion-test",runtime=SteerableFixture())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        server=uvicorn.Server(uvicorn.Config(app,log_level="warning",access_log=False,ws="none"))
        task=asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(.01)
        print("http://127.0.0.1:"+str(sock.getsockname()[1]),flush=True)
        async def watch_parent():
            await asyncio.to_thread(sys.stdin.buffer.read)
            server.should_exit = True

        stop = asyncio.create_task(watch_parent())
        try:
            await task
        finally:
            stop.cancel()


if __name__=="__main__":
    asyncio.run(serve())
