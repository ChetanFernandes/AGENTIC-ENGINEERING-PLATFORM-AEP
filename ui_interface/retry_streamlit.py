import random
import time
from functools import wraps            
import requests
from logger.log import setup_logging
log = setup_logging()


def retry_streamlit(func):
    @wraps(func)
    def retry_logic(*args, **kwargs):
        attempts = 3
        base_delay = 1
        for attempt in range(attempts+1):
            try:
                result = func(*args, **kwargs)
                return result
            except Exception as exc:
                if not is_retryable_error(exc):
                    raise
                if attempt == attempts:
                    log.error("Retries Exhausted for func = %s", func.__name__)
                    raise 

                delay = base_delay * (2 ** attempt) + random.uniform(1,1.5)
                log.info("Stremlit Retry | fucntion:%s, attempts:%s, delay:%.2f seconds",func.__name__, attempt+1, delay)
                time.sleep(delay)
            
    return retry_logic



def is_retryable_error(exc):
    log.info("Checking if error is retrable")
    if isinstance(exc,(requests.exceptions.ConnectionError,requests.exceptions.Timeout)):
        return True

    if isinstance(exc, requests.exceptions.HTTPError):
        status_code = exc.response.status_code
        if status_code in (408, 429):
                return True
    
        if 500 <= status_code <= 599:
            return True
    
        return False


