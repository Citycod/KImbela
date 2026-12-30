"""Executable entry point for preview-only birthday in-app notifications."""

import logging
import os


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if os.environ.get("KIMBELA_PREVIEW") != "1":
        raise SystemExit("Preview birthday scheduler requires KIMBELA_PREVIEW=1")

    from app_config import app
    from scheduler import init_preview_notification_scheduler, run_scheduler_process

    run_scheduler_process(
        app, scheduler_initializer=init_preview_notification_scheduler
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
