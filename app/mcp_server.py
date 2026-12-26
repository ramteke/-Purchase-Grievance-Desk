"""MCP stdio adapter over the existing purchase-grievance application services."""

from __future__ import annotations

from mcp.server import MCPServer
from .agent.deterministic_provider import DeterministicProvider
from .agent.runtime import GrievanceRuntime

def create_mcp_server(runtime, store) -> MCPServer:
    """Create an MCP server that delegates to the same runtime used by FastAPI."""
    service = GrievanceRuntime(store, DeterministicProvider(), runtime.tools.client, runtime.settings)

    def case_with_trace(case: dict) -> dict:
        return {**case, "trace": store.trace(case["case_id"])}

    server = MCPServer(
        "purchase-grievance-system",
        title="Purchase Grievance System",
        instructions=(
            "Investigate purchase complaints using configured business-data sources and return recommendations only. "
            "Never issue refunds, reserve stock, place replacement orders, or promise delivery."
        ),
        version="1.0.0",
        log_level="WARNING",
    )

    @server.tool(structured_output=True)
    def start_purchase_grievance(complaint: str, idempotency_key: str,
                                 structured_request: dict | None = None) -> dict:
        """Create or replay an investigation from a natural-language purchase complaint."""
        return case_with_trace(service.create_case(complaint, idempotency_key, structured_request))

    @server.tool(structured_output=True)
    def submit_grievance_clarification(case_id: str, message: str, idempotency_key: str) -> dict:
        """Submit or replay a clarification or correction for the same grievance case."""
        return case_with_trace(service.message(case_id, message, idempotency_key))

    @server.tool(structured_output=True)
    def resume_grievance_case(case_id: str, idempotency_key: str) -> dict:
        """Explicitly resume a persisted interrupted or failed case without adding a customer message."""
        return case_with_trace(service.resume_case(case_id, idempotency_key))

    @server.tool(structured_output=True)
    def get_grievance_case(case_id: str) -> dict:
        """Read one persisted case's current public state and recommendation."""
        if store.get_case(case_id) is None:
            raise ValueError("Case not found.")
        return case_with_trace(service._public_case(case_id))

    @server.tool(structured_output=True)
    def list_grievance_cases() -> dict:
        """List case identifiers, statuses and timestamps without complaint facts."""
        return {"cases": [{"case_id": case["case_id"], "status": case["status"],
                           "created_at": case["created_at"], "updated_at": case["updated_at"]}
                          for case in store.list_cases()]}

    return server


if __name__ == "__main__":
    from .api.main import runtime, store

    create_mcp_server(runtime, store).run(transport="stdio")
