"""Run the dashboard and grievance API on localhost:8000."""

import os
import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.api.main:app", host=os.getenv("APP_HOST", "127.0.0.1"), port=int(os.getenv("APP_PORT", "8000")), reload=False)
