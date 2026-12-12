from app.executor.langgraph.graph import AgentExecutor
from app.schemas.custom_schemas import RuntimeContextSchema
from langgraph.types import Command
from langchain_core.messages import HumanMessage
from uuid import uuid4
from config.database_config import DB_URI
from app.memory.episodic_memory import EpisodicMemory
from psycopg_pool import AsyncConnectionPool
from logger.log import setup_logging
log = setup_logging()
from app.memory.schema_initializer import initialize_episodic_schema
from app.utilis.utilis import validate_user_id
from config.llm_config import llm_call
from app.guardrails.bedrock_guardrail import BedrockGuardrail, GuardrailBlockedError
from app.utilis.utilis import validate_agent_output
from app.mcp.mcp_manager.mcp_manager import MCPManager
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from contextlib import AsyncExitStack
from app.utilis.postgress_sql_retry import retry_postgres
#- Async: Supports asynchronous database operations.
#- Postgres: Uses PostgreSQL as its database.
#- Saver: Saves and retrieves LangGraph execution checkpoints.
# You are telling LangGraph: Use PostgreSQL to save and retrieve my workflow execution states asynchronously.


class ServiceLayer:
    def __init__(self):
        self.agent_executor = None
        self.checkpointer = None
        self.db_pool = None
        self.llm_open_ai = None
        self.guardrail = BedrockGuardrail()
        self.result = {}

        # Main application resource manager
        self.exit_stack = AsyncExitStack()
        # MCP manager uses the same main resource manager
        self.mcp_manager = MCPManager(self.exit_stack, pool_size=1)
        self.agent_executor = AgentExecutor(self.mcp_manager)
#-----------------------------------------------------------------------------------------
    async def _initialize_checkpointer(self):
        # Temporary resource manager for this retry attempt
        attempt_stack = AsyncExitStack()
        try:
            
            checkpointer = await attempt_stack.enter_async_context(AsyncPostgresSaver.from_conn_string(DB_URI))
            await checkpointer.setup()

        except Exception:
            # Close resources if initialization fails
            await attempt_stack.aclose()
            raise

        else:
            # Transfer cleanup responsibility to the main stack
            self.exit_stack.push_async_callback(attempt_stack.aclose)
            self.checkpointer = checkpointer

    
    async def initiaize_checkpointer(self):
        await retry_postgres(operation=self._initialize_checkpointer,operation_name="Initialize PostgreSQL checkpointer")
        self.graph = self.agent_executor.graph.compile(self.checkpointer)
        log.info("AEP postgress checkpointer initialized")

#---------------------------------------------------------------------------------
    async def initialize_episodic_memory(self):
        self.db_pool = AsyncConnectionPool(
                                                conninfo = DB_URI,
                                                min_size = 1, # keeps the pool small for this learning deployment.
                                                max_size = 5, # limits concurrent database connections from this pool
                                                open = False,# Don't open the pool immediately
                                                timeout = 30, # allows up to 30 seconds to acquire a connection from the pool.
                                                kwargs={"autocommit": True, "options": "-c statement_timeout=30000"}, 
                                                reconnect_timeout=300, # time the pool attempts to establish connections before invoking its reconnect-failed callback.
                                            )
    
        await self.db_pool.open(wait= True,timeout=30) # Maximum time to wait for the pool to open with its minimum connections during startup

        # prepares the required database structures.
        await initialize_episodic_schema(self.db_pool)
        log.info("AEP Postgress episodic memory schema initialized")

        # creates your Python object that will use those database structures.
        self.episodic_memory = EpisodicMemory(self.db_pool)

#-----------------------------------------------------------------------------------
    async def initialize_store_service(self):
        await self.agent_executor.initialize(self.exit_stack) # AsyncPostgresStore – LangGraph long-term store.
        log.info("AEP Postgress STORE initialized")

#-----------------------------------------------------------------------------------
    async def initialize_mcp(self):
        try:
            await self.mcp_manager.create_connection_pool_mcp_server()
        except Exception:
            log.exception("Error occured while initialize_mcp_checkpointer")
            raise
#------------------------------------------------------------------------------------
    
    async def get_payload_data(self,user_name,thread_id,question):
        try:
            user_name = validate_user_id(user_name)
            result = await self.initialize_langgraph(user_name,thread_id,question)
            return result
        except Exception:
            raise


    async def initialize_langgraph(self,user_name,thread_id,question):
        try:
           
            safe_question = await self.guardrail.check_input(question)
            log.info("Input passed Bedrock guardrail")

            execution_id = str(uuid4())
            #self.llm_open_ai = llm_call().port_key(user_name, execution_id)
            self.llm_open_ai = llm_call().open_ai_model()
            runtime_context = RuntimeContextSchema(user_id = user_name, 
                                                   checkpointer =  self.checkpointer , 
                                                   backend = self.agent_executor.store_backend,  
                                                   episodic_memory = self.episodic_memory,
                                                   llm_open_ai = self.llm_open_ai
                                                  )
            
            log.info("Execution_id: %s",execution_id)
            config = {
                        "configurable" : {"thread_id": thread_id},   
                        "metadata": {"user_id": user_name, "execution_id" : execution_id}
                     }

    
    
            log.info("QUESTION RECEIVED BY API: %s", safe_question)

            log.info("========== BEFORE GRAPH AINVOKE ==========")

          
         
            result = await self.graph.ainvoke( {
                
                                                 "user_request": safe_question, 
                                                 "messages" :[HumanMessage(content = safe_question)]
                                                },
                                                  config = config, 
                                                  context = runtime_context
                                              )

            if "__interrupt__" in result:

                # When interrupt occure result may look liek below
               
                    #result = {
                    #"user_request": "Deploy application",
                    #"messages": [...],
                    #"__interrupt__": (...)
                #}
             

                log.info("GRAPH INTERRUPT CAUGHT IN DEEP_AGENT_EXECUTOR:thread_id = %s",thread_id)

                interrupt = result["__interrupt__"][0]

                return {
                            "status":"waiting_for_approval",
                            "thread_id": thread_id,
                            "action_requests":interrupt.value["action_requests"],
                            "review_configs": interrupt.value["review_configs"],
                            "execution_id" : execution_id,
                       }
            
          
            log.info("========== AFTER GRAPH AINVOKE ==========")
            # Validate final agent response using Bedrock Guardrail

            final_answer = result.get("final_answer") # Only getting final_answer field for Agent state

            if final_answer:
         
                safe_response = await validate_agent_output(final_answer,self.guardrail)  
              
                result["final_answer"] = safe_response

                log.info("Final response passed Bedrock Guardrail")

            log.info("Final_agent_output:%s", result.get("final_answer"))
            
            return result

        except GuardrailBlockedError:
            log.exception("Input/Output blocked by Bedrock Guardrail")
            raise

        except RuntimeError:
            raise
            
        except Exception:
            log.exception("Error while executing LangGraph")
            raise

    async def interrupt_resume(self,decisions,thread_id,user_name, execution_id):
        try:
            runtime_context = RuntimeContextSchema(user_id = user_name, 
                                                   checkpointer =  self.checkpointer , 
                                                   backend = self.agent_executor.store_backend, 
                                                   episodic_memory = self.episodic_memory,
                                                   llm_open_ai = self.llm_open_ai)
            
            config = {"configurable" : {"thread_id": thread_id},   "metadata": {"user_id": user_name, "execution_id" : execution_id}}

            log.info("RESUMING GRAPH: thread_id=%s decision=%s", thread_id, decisions)

     
            result = await self.graph.ainvoke(  
                                                Command(resume={
                                                        "decisions": decisions
                                                        } 
                                                    
                                                ),
                                                config = config,
                                                context = runtime_context
                                                )
            if "__interrupt__" in result:
                log.info("Another HITL interrupt occurred")
                interrupt = result["__interrupt__"][0]

                return {
                    "status": "waiting_for_approval",
                    "thread_id": thread_id,
                    "action_requests": interrupt.value["action_requests"],
                    "review_configs": interrupt.value["review_configs"],
                    "execution_id":execution_id,
                   }

            log.info("========== AFTER GRAPH AINVOKE_POST_Interrupt ==========")
            

            # Validate final response after HITL resume
            final_answer = result.get("final_answer")

            if final_answer:
                safe_response = await validate_agent_output(final_answer,self.guardrail)
                result["final_answer"] = safe_response
                log.info("Resumed response passed Bedrock Guardrail")

            log.info("Final_agent_output:%s", result.get("final_answer"))
                        
            return result

        except GuardrailBlockedError:
            log.exception("Input/Output blocked by Bedrock Guardrail")
            raise

        except RuntimeError:
            raise
    
        except Exception:
            log.exception("Error while resuming LangGraph")
            raise





    
   
