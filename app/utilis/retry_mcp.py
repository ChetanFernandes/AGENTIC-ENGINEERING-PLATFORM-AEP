import random
import asyncio
from functools import wraps            
import httpx2
from logger.log import setup_logging
log = setup_logging()


def retry_mcp(func):
    @wraps(func)
    async def retry_logic(*args, **kwargs):
        attempts = 3
        backoff_delay = 1
        for attempt in range(attempts + 1):
            try:
                result = await func(*args, **kwargs)
                return result

            except Exception as exc:
                if not is_retryable_mcp_error(exc):
                    raise

                if attempt == attempts:
                    log.exception("MCP RETRIES EXHAUSTED | function=%s",func.__name__)
                    raise

                delay = backoff_delay * (2**attempt) + random.uniform(0,1.5)
                log.warning("MCP RETRY | function=%s | attempt=%s | delay=%.2f",
                    func.__name__,
                    attempt + 1,
                    delay
                )
                await asyncio.sleep(delay)

    return retry_logic


    
def is_retryable_mcp_error(exc: Exception) -> bool:
    while exc is not None:
        # Network and connection failures
        if isinstance(exc,
            (
                httpx2.TimeoutException,
                httpx2.NetworkError,
                httpx2.RemoteProtocolError,
            )
        ):
            return True

        # Temporary HTTP errors
        if isinstance(exc, httpx2.HTTPStatusError):
            status_code = exc.response.status_code

            if status_code in (408, 429):
                return True

            if 500 <= status_code <= 599:
                return True
        exc = exc.__cause__ or exc.__context__

    return False