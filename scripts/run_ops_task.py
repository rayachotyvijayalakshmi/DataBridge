"""CLI runner for scheduled or manual DataBridge operational automation tasks."""

from __future__ import annotations

import argparse
import json
import sys

from core.exceptions import ConfigurationError, DataBridgeError
from core.settings import load_runtime_settings
from services.operations_service import OPERATIONAL_TASKS, run_operational_task


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute a DataBridge operational task cleanly.")
    parser.add_argument(
        "--task",
        required=True,
        choices=list(OPERATIONAL_TASKS),
        help="Operational task to run.",
    )
    parser.add_argument(
        "--trigger",
        default="Scheduled",
        choices=["Manual", "Scheduled"],
        help="Trigger mode (Scheduled requires DATABRIDGE_ENABLE_SCHEDULER=true).",
    )
    parser.add_argument(
        "--schedule-key",
        default=None,
        help="Optional unique schedule slot key to enforce duplicate-job idempotency.",
    )
    parser.add_argument(
        "--window-minutes",
        type=int,
        default=60,
        help="Duplicate guard window in minutes for Scheduled triggers.",
    )
    args = parser.parse_args(argv)

    try:
        cfg = load_runtime_settings(strict_production=False)
        if args.trigger == "Scheduled" and not cfg.enable_scheduler:
            print(
                json.dumps(
                    {
                        "status": "Disabled",
                        "message": "Scheduled operational tasks are disabled (set DATABRIDGE_ENABLE_SCHEDULER=true to enable).",
                    }
                )
            )
            return 0

        res = run_operational_task(
            args.task,
            trigger_type=args.trigger,
            schedule_key=args.schedule_key,
            schedule_window_minutes=args.window_minutes,
            allow_system_scheduler=(args.trigger == "Scheduled"),
            db_path=cfg.db_path,
            uploads_dir=cfg.uploads_dir,
            backups_dir=cfg.backups_dir,
            logs_dir=cfg.logs_dir,
        )
        print(json.dumps({"task_run_id": res["task_run_id"], "status": res["status"], "summary": res["summary"]}))
        return 0
    except (ConfigurationError, DataBridgeError) as exc:
        print(json.dumps({"status": "Failed", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
