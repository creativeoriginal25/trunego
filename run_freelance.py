import os
import socket
import threading
import webbrowser
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)
import uvicorn

from freelance.server import app

if __name__ == "__main__":
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/quickmatch"
    print("Open", url, flush=True)
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
