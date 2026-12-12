
import asyncio
from fastapi import FastAPI
from contextlib import asynccontextmanager

from logger.log import setup_logging
log = setup_logging()

from fast_api.service_layer import ServiceLayer
from app.schemas.fast_api_schema import ChatRequest, ResumeRequest
from app.guardrails.bedrock_guardrail import GuardrailBlockedError
from fastapi import HTTPException


service_layer = ServiceLayer()

@asynccontextmanager
async def lifespan(app):
    try:
        loop = asyncio.get_running_loop()

        await service_layer.initiaize_checkpointer()
        await service_layer.initialize_episodic_memory()
        await service_layer.initialize_store_service()
        await service_layer.initialize_mcp()

        log.info("Application started")
        yield
        #log.info("Shutting down AEP application")
        
    except Exception:
        log.exception("Error during AEP application lifecycle")
        raise

    finally:
        #log.info("Application shutting down. Closing MCP manager.")
        log.info("Application shutting down.")
        await service_layer.exit_stack.aclose()
        if service_layer.db_pool is not None:
            await service_layer.db_pool.close()
        log.info("Application shutdown completed.")


app = FastAPI(title = "AEP", lifespan = lifespan)


@app.get("/")
def app_testing():
    return "Welcome to Agentic AEP Platforms"

@app.get("/health")
async def health():
    return {
        "status": "running",
        "service": "AEP"
    }

@app.post('/chat')
async def user_input(data:ChatRequest):
    try:
        return await service_layer.get_payload_data(data.user_name, data.thread_id , data.question)

    except GuardrailBlockedError:
        raise HTTPException(
            status_code=403,
            detail=(
                "Your request could not be processed because it triggered "
                "one or more of our security or safety policies. "
                "Please review your input and submit a request that "
                "complies with AEP usage guidelines."
            )
        )
    except Exception:
        log.exception("Error while processing the request")
        raise

@app.post('/resume')
async def interrupt_resume(data:ResumeRequest):
    try:
        return await service_layer.interrupt_resume(data.decisions, data.thread_id, data.user_name, data.execution_id)
    except Exception:
        log.exception("Error while processing the interruptrequest")
        raise





