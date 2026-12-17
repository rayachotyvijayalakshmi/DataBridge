"""Container and CLI health check entrypoint for DataBridge."""

from __future__ import annotations

import json
import sys

from services.monitoring_service import evaluate_http_health_payload


def main() -> int:
    http_status, payload = evaluate_http_health_payload()
    print(json.dumps(payload, indent=2))
    return 0 if http_status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
