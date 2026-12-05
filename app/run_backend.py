"""Run the conventional backend simulator on localhost:8001."""

import os
import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.simulator.backend:backend_app", host=os.getenv("BACKEND_HOST", "127.0.0.1"), port=int(os.getenv("BACKEND_PORT", "8001")), reload=False)
