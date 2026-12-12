import os
import boto3
from botocore.config import Config
import asyncio

class GuardrailBlockedError(Exception):
    """Raised when content violates a Bedrock input Guardrail policy."""
    pass

class BedrockGuardrail:
    def __init__(self):
        retry_config = Config(retries = {"mode":"standard","total_max_attempts": 2})
        # mode="standard"	Uses AWS standard retry strategy
        # total_max_attempts = 4	1 initial request + 3 retries

        self.client = boto3.client("bedrock-runtime", region_name = os.getenv("AWS_REGION","us-east-1"),config = retry_config)
        self.guardrail_id = os.getenv("BEDROCK_GUARDRAIL_ID")
        self.guardrail_version = os.getenv("BEDROCK_GUARDRAIL_VERSION", "1")
        if not self.guardrail_id:
            raise ValueError("BEDROCK_GUARDRAIL_ID is missing")

    def _contains_blocked_assesment(self,data):
        """Check whether any policy assessment explicitly blocked content."""
        if isinstance(data, dict):
             for value in data.values():
                if value == "BLOCKED":
                     return True
                if isinstance(value,(dict,list)):
                    if self._contains_blocked_assesment(value):
                        return True

        
        elif isinstance(data, list):
            for item in data:
                if self._contains_blocked_assesment(item):
                    return True

        return False

    async def check(self, text: str, source: str) -> str:
        '''Calls AWS Bedrock ApplyGuardrail API'''

        response = await asyncio.to_thread(
            self.client.apply_guardrail,
            guardrailIdentifier=self.guardrail_id,
            guardrailVersion=self.guardrail_version,
            source=source,
            content=[
                {
                    "text": {
                        "text": text
                    }
                }
            ]
        )

        print('response_metadata\n',response.get("ResponseMetadata"))
        print()
        print('usage\n',response.get("usage"))
        print()
        print('assessments\n',response.get("assessments"))
        print()
        print('guardrailCoverage\n',response.get("guardrailCoverage"))
        print()
        print('outputs\n',response.get("outputs"))
        print()

        action = response["action"]       # NONE = passed, GUARDRAIL_INTERVENED = blocked
        action_reason = response.get("actionReason")
        outputs = response.get("outputs", [])
        assessments = response.get("assessments", [])
   

        status_icon = "INTERVENED" if action == "GUARDRAIL_INTERVENED" else "PASSED"
        print(f"Result : {status_icon} (action={action}) (action_reason = {action_reason})")
        if status_icon == "PASSED":
            return text

        # Show which policy triggered if blocked
        if action == "GUARDRAIL_INTERVENED":
            for assessment in assessments:
                if "topicPolicy" in assessment:
                    for topic in assessment["topicPolicy"].get("topics", []):
                        if topic["action"] == "BLOCKED":
                            print(f"         → Topic policy triggered: '{topic['name']}'")
                if "contentPolicy" in assessment:
                    for f in assessment["contentPolicy"].get("filters", []):
                        if f["action"] == "BLOCKED":
                            print(f"         → Content filter triggered: {f['type']} (confidence={f['confidence']})")

                # Check whether any policy explicitly blocked the content
            if self._contains_blocked_assesment(assessments): # Explicit BLOCKED assessment - raise exception
                    raise GuardrailBlockedError("Content blocked by AEP security policies.")
            
            # If no blocking assessment,  PII masking (ANONYMIZED) with sanitized output - 	Return sanitized output
            if outputs: 
                return outputs[0]["text"]

            # Intervention without blocked assessment and without output - Raise exception
            raise GuardrailBlockedError("Content blocked by AEP security policies.")

         # Case 3: Unexpected response
        raise RuntimeError(f"Unexpected Bedrock Guardrail action: {action}")


        #print(json.dumps(response, indent=2, default=str))
        #print("Response_values",response.keys()) 
        # Response_values dict_keys(['ResponseMetadata', 'usage', 'action', 'actionReason', 'outputs', 'assessments', 'guardrailCoverage'])
        #print("Action ->", response.get("action"))
 


    async def check_input(self, text: str) -> str:
        '''Checks user prompts before sending them to agents'''
        return await self.check(text, source="INPUT")
    

    async def check_output(self, text: str) -> str:
        '''Checks agent responses before returning them'''
        return await self.check(text, source="OUTPUT")
 
#Your retry configuration handles transient AWS API failures, such as:
#Error	Retry behaviour
#Throttling (429)	Retry
#Temporary service errors	Retry
#Connection errors	Retry
#Invalid request (400)	Generally no retry
#Access denied (403)	Generally no retry
#Guardrail content blocked	No retry