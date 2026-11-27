# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""One-shot bootstrap the ECS service runs at container start, before uvicorn: migrate then seed.

Run as: python -m app.bootstrap
"""

import logging

from .migrate import run_migrations
from .seed import seed

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


def main() -> None:
    run_migrations()
    seed()
    logger.info("Bootstrap complete (schema ensured + demo data seeded)")


if __name__ == "__main__":
    main()
