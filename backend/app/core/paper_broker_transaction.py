"""Serialize changes to the in-memory paper broker and keep them in step with storage."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass

from fastapi import HTTPException, Request
from trading.broker.paper_broker import BrokerCheckpoint, PaperBroker


@dataclass
class PaperBrokerTransaction:
    broker: PaperBroker
    _checkpoint: BrokerCheckpoint
    committed: bool = False

    def commit(self) -> None:
        """Mark the changes as saved; from here on a failure no longer undoes them."""
        self.committed = True


@asynccontextmanager
async def paper_broker_transaction(request: Request) -> AsyncIterator[PaperBrokerTransaction]:
    """Hold the paper order lock and undo in-memory broker changes unless committed.

    Call `commit()` right after the changes are saved. If the block raises before
    that, for example because the database write failed, the broker is restored
    to the state it had when the block started.
    """
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    lock = getattr(request.app.state, "paper_order_lock", None) or nullcontext()
    async with lock:
        transaction = PaperBrokerTransaction(broker, broker.checkpoint())
        try:
            yield transaction
        except BaseException:
            if not transaction.committed:
                broker.rollback(transaction._checkpoint)
            raise
