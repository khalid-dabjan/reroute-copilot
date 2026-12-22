"""Seed entry point for `make seed`. Data arrives in M2 (scenario) and M4 (policies)."""

import logging

from app.config import get_settings
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)


def main() -> None:
    configure_logging(get_settings().log_level)
    logger.info("Nothing to seed yet: the scenario arrives in M2 and policies in M4.")


if __name__ == "__main__":
    main()
