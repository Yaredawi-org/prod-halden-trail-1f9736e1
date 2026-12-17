import sys
import json
import uuid
from typing import Any, Dict, Optional


class JsonRpcSession:
    def __init__(self, in_stream=sys.stdin, out_stream=sys.stdout):
        self.in_stream = in_stream
        self.out_stream = out_stream
        self._msg_counter = 0

    def send_response(self, req_id: Any, result: Dict[str, Any]) -> None:
        payload = {"id": req_id, "result": result}
        self.out_stream.write(json.dumps(payload) + "\n")
        self.out_stream.flush()

    def send_error(self, req_id: Any, code: int, message: str) -> None:
        payload = {"id": req_id, "error": {"code": code, "message": message}}
        self.out_stream.write(json.dumps(payload) + "\n")
        self.out_stream.flush()

    def call_world(self, tool_name: str, arguments: Dict[str, Any], idempotency_key: Optional[str] = None) -> Dict[str, Any]:
        self._msg_counter += 1
        call_id = f"call-{self._msg_counter}-{uuid.uuid4().hex[:8]}"
        params: Dict[str, Any] = {
            "tool_name": tool_name,
            "arguments": arguments,
        }
        if idempotency_key is not None:
            params["idempotency_key"] = idempotency_key

        req_msg = {
            "id": call_id,
            "method": "world.call",
            "params": params
        }
        self.out_stream.write(json.dumps(req_msg) + "\n")
        self.out_stream.flush()

        line = self.in_stream.readline()
        if not line:
            raise ConnectionError("EOF reached while waiting for world.call response")
        resp = json.loads(line.strip())
        if "error" in resp and resp["error"]:
            raise RuntimeError(f"world.call error: {resp['error']}")
        return resp.get("result", {})
