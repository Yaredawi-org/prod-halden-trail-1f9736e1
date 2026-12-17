import sys
import json
from src.config import PolicyConfig
from src.rpc import JsonRpcSession
from src.engine import PolicyEngine


def main():
    session = JsonRpcSession()
    policy = PolicyConfig()
    engine = PolicyEngine(session, policy)

    for line in session.in_stream:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            session.send_error(None, -32700, f"Parse error: {str(e)}")
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        if method == "health":
            session.send_response(req_id, {"ok": True})
        elif method == "deliver":
            kind = params.get("kind", "")
            virtual_now = params.get("virtual_now", "2026-12-15T11:00:00Z")
            payload = params.get("payload", {})
            try:
                status, summary = engine.handle_event(kind, virtual_now, payload)
                session.send_response(req_id, {"status": status, "summary": summary})
            except Exception as ex:
                session.send_response(req_id, {"status": "rejected", "summary": f"Error handling event: {str(ex)}"})
        elif method == "update_policy":
            try:
                new_policy = PolicyConfig(**params)
                engine.policy = new_policy
                session.send_response(req_id, {"ok": True, "summary": "Policy updated successfully"})
            except Exception as ex:
                session.send_error(req_id, -32602, f"Invalid policy params: {str(ex)}")
        else:
            session.send_error(req_id, -32601, f"Method '{method}' not found")


if __name__ == "__main__":
    main()
