"""Run one opt-in live public-repository answer through the FastAPI app."""

import argparse
import asyncio
import json

import httpx

from backend.main import app


async def run(repository_url: str, question: str) -> bool:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local",
                                 timeout=300) as client:
        response = await client.post("/api/v1/agent/ask", json={
            "repository_url": repository_url, "question": question,
        })
    data = response.json()
    print(json.dumps({
        "http_status": response.status_code,
        "request_id": response.headers.get("X-Request-ID"),
        "status": data.get("status"),
        "destination_agents": [task.get("agent") for task in data.get("planning", {}).get("tasks", [])],
        "task_statuses": [item.get("status") for item in (data.get("execution") or {}).get("results", [])],
        "task_errors": [item.get("error") for item in (data.get("execution") or {}).get("results", [])],
        "answer": data.get("answer") if response.status_code == 200 else None,
        "safe_detail": data.get("detail") if response.status_code != 200 else None,
    }, indent=2))
    return response.status_code == 200 and data.get("status") == "answered"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Authorize model and GitHub requests")
    parser.add_argument("--repository-url", default="https://github.com/psf/requests")
    parser.add_argument("--question", default="What is the default branch of this repository?")
    args = parser.parse_args()
    if not args.live:
        parser.error("Add --live to make one billable model request and public GitHub reads")
    if not asyncio.run(run(args.repository_url, args.question)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
