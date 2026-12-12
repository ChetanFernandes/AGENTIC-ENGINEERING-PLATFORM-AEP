import asyncio
import random
from typing import Awaitable, Callable, TypeVar
import psycopg
from psycopg_pool import PoolTimeout
from logger.log import setup_logging
log = setup_logging()
T = TypeVar("T")


def is_retryable_postgres_error(exc: Exception) -> bool:

    # Connection pool timeout
    if isinstance(exc, PoolTimeout):
        return True

    # Check PostgreSQL SQLSTATE
    sqlstate = getattr(exc, "sqlstate", None)

    if sqlstate:
        return (
            sqlstate.startswith("08")
            or sqlstate in {
                "40001",
                "40P01",
                "57P01",
                "57P02",
                "57P03",
            }
        )

    # Connection-related errors without SQLSTATE
    if isinstance(exc, psycopg.OperationalError):
        return True

    return False

#Think of it as two separate questions:
#1. Callable: What are we passing to the retry function?
#2. Awaitable: What does that function return?

async def retry_postgres(
    operation: Callable[[], Awaitable[T]],
    operation_name: str,
    max_retries: int = 3,
    base_delay: float = 1,
    overall_timeout:float = 60
):
    timeout_scope = asyncio.timeout(overall_timeout)
    try:
        async with timeout_scope:
            for attempt in range(max_retries + 1):
                try:
                    return await operation() # await initialize_episodic_schema_once(db_pool)

                except Exception as exc:
                    if not is_retryable_postgres_error(exc):
                        raise

                    if attempt == max_retries:
                        log.exception(
                            "PostgreSQL operation '%s' failed after %s attempts",
                            operation_name,
                            attempt + 1,
                        )
                        raise

                    delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)

                    log.warning(
                        "PostgreSQL operation '%s' failed. "
                        "Retrying attempt %s/%s in %.2f seconds. Error: %s",
                        operation_name,
                        attempt + 1,
                        max_retries,
                        delay,
                        exc,
                    )

                    await asyncio.sleep(delay)

    except TimeoutError:
        if timeout_scope.expired():
            log.error("PostgreSQL operation '%s' exceeded overall timeout of %s seconds",operation_name,overall_timeout)
        raise

    #async def retry_postgres(operation, *args, max_retries=3):
    #for attempt in range(max_retries + 1):
        #try:
            #return await operation(*args)