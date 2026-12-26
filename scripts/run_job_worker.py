"""Start the background worker; see ``app.worker`` for what it does and its settings."""

from __future__ import annotations

import asyncio

from app.worker import main

if __name__ == "__main__":
    asyncio.run(main())
