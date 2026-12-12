
from dotenv import load_dotenv
load_dotenv()
from mcp import MCPError
import json
from langchain_core.prompts import ChatPromptTemplate
from typing_extensions import Any
from app.schemas.agent_output_schema import AgentOutput
from langchain_core.messages import AIMessage, ToolMessage
from deepagents.backends import LangSmithSandbox
from logger.log import setup_logging
import asyncio
from app.guardrails.bedrock_guardrail import BedrockGuardrail, GuardrailBlockedError
guardril = BedrockGuardrail

log = setup_logging()
import re


def validate_user_id(user_id: str) -> str:
    log.info("Before_validation:%s",user_id)
    user_id = user_id.strip()
    if not user_id:
        raise ValueError("user_id cannot be empty")
    user_id = re.sub(r"[^a-zA-Z0-9._@+:\-~]", "_", user_id)
    log.info("After_validation:%s",user_id)
    return user_id

def is_broken_mcp_session(exc: Exception) -> bool:
    """ To check is currect MCP session is broken or not"""

    if isinstance(exc, MCPError):

        message = str(exc).lower()

        if "session not found" in message:
            return True

    return False


def print_agent_output(agent_output):
    data = agent_output.model_dump()
    print("\n" + "=" * 70)
    print("AGENT EXECUTION RESULT")
    print("=" * 70)
    print(f"\nStatus:\n{data.get('status')}")
    print(f"\nSummary:\n{data.get('summary')}")
    print(f"\nResult:\n{data.get('result')}")
    errors = data.get("errors")

    if errors:
            print("\nErrors:")
            for error in errors:
                print(f"  - {error}")

    metadata = data.get("metadata")

    if metadata:
            print("\nMetadata:")
            print(json.dumps(metadata,indent=2, ensure_ascii=False))

    print("=" * 70)

def extract_learning(experience, existing_learning,llm_openai,LearningOutput):
    try:
        structured_llm = llm_openai.with_structured_output(LearningOutput, method = "function_calling")
        prompt = """
                    You analyze an agent's execution experience.

                    Determine whether the experience contains a genuinely reusable lesson
                    that could help an agent perform better in a future execution.

                    A reusable lesson can be:

                    - a mistake and how to avoid it
                    - a failed approach and a better approach
                    - a stable, reusable tool/environment/workspace constraint
                    - a reusable procedure or pattern discovered during execution
                    - a successful approach that is broadly reusable in future executions

                    A learning must describe a reusable rule, pattern, constraint, mistake,
                    or procedure — not merely report what happened during this execution.

                    Do NOT create learning from temporary execution-specific facts such as:

                    - file paths
                    - commit SHAs
                    - branch names
                    - repository contents
                    - tool output
                    - logs
                    - execution results
                    - temporary state
                    - task-specific values
                    - artifacts

                    Do not create a lesson merely because an execution was successful
                    or produced an interesting result.

                    If the experience contains no genuinely reusable information,
                    return has_learning=false.

                    If the same or substantially similar lesson already exists in
                    Existing learning, return has_learning=false.

                    Do not create a new lesson that merely restates, slightly rephrases,
                    or narrows an existing general lesson unless it adds meaningfully
                    new reusable information.

                    If reusable learning exists, write it as a concise standalone lesson
                    that can be added directly to SKILL.md.

                    Execution experience:
                    {experience}

                    Existing learning:
                    {existing_learning}
                    """
        learning_chain = ChatPromptTemplate.from_messages([("system",prompt)]) | structured_llm
        result = learning_chain.invoke({"experience" : experience, "existing_learning":existing_learning})
        return result
    except Exception:
        log.exception("Error occured while extracting learning")



def detect_execution_event(messages):
    """ To extract content and error in case final output returned by message is not structured response"""
    try:
        details = {"AI_content": None, "Tool_content":None, "tool_errors": []}

        for message in reversed(messages):
        
            if isinstance(message,AIMessage):
                content = message.content
                if details["AI_content"] is None:
                    details["AI_content"] = content

            if isinstance(message,ToolMessage):
                if message.status == "error":
                    content = message.content
                    
                    if isinstance(content, str):
                        details["tool_errors"].append(content)
                    elif isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            if block.get("type") == "text":
                                text = block.get("text")
                                if text:
                                    details["tool_errors"].append(text)


        return details
    except Exception:
        log.exception("Error occured while extracting for finaloutput")

def normalize_agent_output(result:dict|Any) -> AgentOutput:
    """ To normalize final agent output"""
    try:
        # ---------------------------------------------------------
        # CASE 1: Deep Agent returned structured_response
        # ---------------------------------------------------------
        structured_response = result.get("structured_response")

        if isinstance(structured_response, AgentOutput):
            return structured_response

        if structured_response is not None:
            try:
                return AgentOutput.model_validate(structured_response)
            except Exception:
                log.exception("Structured response dont support the AgentOutput Schema")
                raise

        # ---------------------------------------------------------
        # CASE 2: No structured_response
        #         Try final AIMessage
        # ---------------------------------------------------------

        messages = result.get("messages", [])

        if not messages:
            return AgentOutput(
                status="Failed",
                summary="Agent completed without producing a response.",
                result=None,
                errors=["No messages returned by the agent."]
            )


        details = detect_execution_event(messages)

        errors = []

        AI_content = details.get("AI_content",None)

        tool_errors = details.get("tool_errors",None)

        if tool_errors:
            errors.extend(tool_errors)
        
        # ---------------------------------------------------------
        # CASE 2A: content is a string
        # ---------------------------------------------------------
        if isinstance(AI_content,str):
            log.info("Agent returned output in form of string")
            text = AI_content.strip()
            #Try JSON first
            try:
                parsed = json.loads(text)
                return AgentOutput.model_validate(parsed)
            except(json.JSONDecodeError,ValueError,TypeError):
                pass

                   # Not JSON → treat it as normal agent output
            return AgentOutput(
                status="Partial_Success",
                result = text,
                errors = errors,
                metadata={
                    "output_source": "ai_message_text",
                    "structured_response_missing": True
                }
            )

        # ---------------------------------------------------------
        # CASE 2B: content is a list of content blocks
        # ---------------------------------------------------------
        if isinstance(AI_content,list):
            log.info("Agent returned output in form of list")
            text_parts = []

            for block in AI_content:
                if not isinstance(block,dict):
                    continue

                if block.get("type") == "text":
                    text = block.get("text")
                    if text:
                        text_parts.append(text)
            
            text = "\n\n".join(text_parts).strip()
            
            if text:

                # Try json
                try:
                    parsed = json.loads(text)
                    return AgentOutput.model_validate(parsed)
                except (json.JSONDecodeError, ValueError, TypeError):
                    pass

                return AgentOutput(
                            status="Partial_Success",
                            result = text,
                            errors = errors,
                            metadata={
                                "output_source": "ai_message_text_blocks",
                                "structured_response_missing": True
                            }
                        )

        # ---------------------------------------------------------
        # CASE 3: Nothing usable
        # ---------------------------------------------------------
        return AgentOutput(
            status="Failed",
            summary="Agent did not produce a usable response.",
            result = None,
            errors=[
                    "structured_response was missing and final AIMessage contained no usable text.",
                    *errors
            ],
            metadata={"structured_response_missing": True}
        )
    except Exception:
        log.exception("Error occured while normalizing agent output")
        raise

        
            
def format_previous_question(previous_messages:list,current_question):
    requests = []
    for message in previous_messages:
        if message != current_question:
                requests.append(message)

    return "\n\n".join(f"previous_requests: {i+1}: {message}" for i, message in enumerate(requests))

import time

def wait_for_sandbox_deletion(client,sandbox_name:str, timeout:int = 60, poll_interval:float = 2)-> bool:

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        sandboxes  = client.list_sandboxes()
        existing = next((sandbox for sandbox in sandboxes if sandbox.name =="aep-sandbox"),None)
        if existing is None:
            log.info("Sandbox deletion completed: %s", sandbox_name)
            return True
        
        status_info = client.get_sandbox_status(sandbox_name)
        status = status_info.status.lower()
        log.info("Sandbox %s status: %s", sandbox_name, status)
        
        time.sleep(poll_interval)

    raise TimeoutError(
        f"Sandbox '{sandbox_name}' was still deleting "
        f"after {timeout} seconds"
    )


def sandbox_provision(client):
    name = "aep-sandbox"
    try:
        sandboxes = client.list_sandboxes()
        ls_sandbox = next((sandbox for sandbox in sandboxes if sandbox.name == name),None)
        log.info("List of existing sandbox:%s",  ls_sandbox)

        if ls_sandbox is None:
            ls_sandbox = client.create_sandbox(name=name, timeout=600,)
            log.info("Created sandbox: %s", ls_sandbox.name)

        else:
            status_info =  client.get_sandbox_status(ls_sandbox.name)
            current_status = status_info.status.lower()
            log.info(
                "Existing sandbox: %s, status: %s",
                name,
                current_status)

            if current_status in ("running","ready","idle",):
                ls_sandbox = client.get_sandbox(name)
                log.info("Reusing Sandbox:%s", ls_sandbox.name)

            elif current_status == "provisioning":
                ls_sandbox = client.wait_for_sandbox(name, timeout=600,)
                log.info("Sandbox is ready: %s", name)
    

            elif current_status == "stopped":
                ls_sandbox = client.start_sandbox(name, timeout=600,)
                log.info("Sandbox restarted: %s", name)

            elif current_status in ("failed", "deleting"):
                if current_status == "failed":
                    client.delete_sandbox(name)
                    log.info("Requested deletion of failed sandbox: %s", name)

                wait_for_sandbox_deletion(client, ls_sandbox.name)
        
                ls_sandbox = client.create_sandbox(name=name,  timeout=600,)
                log.info("Created replacement sandbox: %s", name)

            else:
                raise RuntimeError(
                    f"Unexpected status for sandbox '{name}': "
                    f"{current_status}"
                )

        sandbox_backend = LangSmithSandbox(sandbox = ls_sandbox)

        return sandbox_backend , ls_sandbox
    except Exception:
        log.exception("Sandbox provisioning failed")
        raise
        
    

async def validate_agent_output(final_answer:AgentOutput,guardrail):
    if not isinstance(final_answer,AgentOutput):
        raise TypeError(f"Expected AgentOutput, received {type(final_answer).__name__}")
    tasks = []
    if final_answer.summary is not None:
        tasks.append(guardrail.check_output(final_answer.summary))
    
    if final_answer.result is not None:
        tasks.append(guardrail.check_output(final_answer.result))

    if final_answer.errors is not None:
        for error in final_answer.errors:
            tasks.extend(guardrail.check_output(error))
        

    cleaned_result = await asyncio.gather(*tasks)

    index = 0

    if final_answer.summary is not None:
        final_answer.summary = cleaned_result[index]
        index += 1

    if final_answer.result is not None:
        final_answer.result = cleaned_result[index]
        index += 1

    if final_answer.errors is not None:
        final_answer.errors = cleaned_result[index:]

    return final_answer




    

    
