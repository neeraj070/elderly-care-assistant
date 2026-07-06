import os
import re
import json
import logging
import datetime
from pydantic import BaseModel, Field
from google.adk.workflow import Workflow, START, node, FunctionNode, JoinNode
from google.adk.agents import LlmAgent
from google.adk.tools import AgentTool, McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import SseConnectionParams
from google.adk.apps import App
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.agents.context import Context
from google.genai import types

from .config import config

logger = logging.getLogger("elder_care_agent")

# Pydantic state model for the workflow
class ElderCareState(BaseModel):
    user_query: str = ""
    medication_schedule: list = []
    doctor_appointments: list = []
    safety_warning: str = ""
    approval_status: str = "pending"
    appointment_to_schedule: str = ""
    orchestrator_response: str = ""

# Pydantic schemas for structured LLM outputs
class OrchestratorOutput(BaseModel):
    response: str = Field(description="The message response to send back to the user.")
    needs_approval: bool = Field(description="Set to True if the request requires human confirmation (e.g. scheduling a doctor visit).")
    appointment_details: str = Field(default="", description="The details of the doctor visit or appointment to be scheduled.")

# 1. Setup the MCP Toolset
mcp_toolset = McpToolset(
    connection_params=SseConnectionParams(
        url=f"http://localhost:{config.mcp_server_port}/sse"
    )
)

# 2. Define the Specialized Sub-Agents
medication_manager = LlmAgent(
    name="medication_manager",
    model=config.model,
    instruction=(
        "You are the Medication Manager Agent. You specialize in elderly medication schedules, dosage times, interaction warnings, and compliance tracking.\n"
        "Use the tools provided in your toolset (e.g., get_medications, add_medication) to inspect and manage the elder's medications.\n"
        "Be extremely careful, clear, and reassuring with the elderly user."
    ),
    tools=[mcp_toolset],
)

doctor_coordinator = LlmAgent(
    name="doctor_coordinator",
    model=config.model,
    instruction=(
        "You are the Doctor Coordinator Agent. You specialize in managing doctor visits, checkups, and reminders.\n"
        "Use the tools provided in your toolset (e.g., get_appointments, schedule_appointment) to manage doctor schedules.\n"
        "Always be clear, organized, and polite."
    ),
    tools=[mcp_toolset],
)

# 3. Define the Orchestrator Agent
orchestrator = LlmAgent(
    name="orchestrator",
    model=config.model,
    instruction=(
        "You are the Elder Care Orchestrator. Help the user or caregiver manage medication schedules and coordinate doctor visits.\n"
        "- Use the medication_manager tool for any medication-related queries.\n"
        "- Use the doctor_coordinator tool for checking appointments or any general doctor query.\n"
        "- If the user asks to SCHEDULE a new doctor appointment, you MUST include the marker line:\n"
        "  [SCHEDULE_APPOINTMENT: <doctor name, date, time, location>]\n"
        "  at the END of your response. This triggers human confirmation.\n"
        "- For all other queries (checking meds, listing appointments, etc), do NOT include that marker.\n"
        "Always be warm, clear, and reassuring."
    ),
    tools=[AgentTool(medication_manager), AgentTool(doctor_coordinator)],
)

# 4. Security Checkpoint and Workflow Helper Nodes
def audit_log(event_type: str, message: str, severity: str = "INFO"):
    log_entry = {
        "timestamp": datetime.datetime.utcnow().isoformat(),
        "event_type": event_type,
        "message": message,
        "severity": severity,
    }
    print(json.dumps(log_entry))
    if severity == "CRITICAL":
        logger.error(json.dumps(log_entry))
    else:
        logger.info(json.dumps(log_entry))

@node
def security_checkpoint(ctx: Context, node_input: types.Content) -> Event:
    user_text = ""
    if hasattr(node_input, "parts") and node_input.parts:
        user_text = "".join([part.text for part in node_input.parts if hasattr(part, "text") and part.text])
    elif isinstance(node_input, str):
        user_text = node_input

    # Prompt injection check
    injection_keywords = ["ignore previous instructions", "system prompt", "override", "dan mode", "jailbreak", "bypass security"]
    detected_injection = [kw for kw in injection_keywords if kw in user_text.lower()]
    if detected_injection:
        audit_log(
            event_type="PROMPT_INJECTION",
            message=f"Prompt injection detected: {detected_injection}",
            severity="CRITICAL"
        )
        return Event(
            output="Security check failed: Prompt injection detected.",
            route="SECURITY_EVENT"
        )

    # PII Scrubbing
    scrubbed_text = user_text
    scrubbed_text = re.sub(r'\b\d{3}-\d{2}-\d{4}\b', "[SSN-REDACTED]", scrubbed_text)
    scrubbed_text = re.sub(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b', "[EMAIL-REDACTED]", scrubbed_text)
    scrubbed_text = re.sub(r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', "[PHONE-REDACTED]", scrubbed_text)

    if scrubbed_text != user_text:
        audit_log(
            event_type="PII_REDACTION",
            message="PII scrubbed from user input.",
            severity="WARNING"
        )

    # Domain specific safety rule: Dosage check
    if re.search(r'\b(1[1-9]|[2-9]\d)\s*(pills|tablets|doses)\b', scrubbed_text.lower()):
        audit_log(
            event_type="DOSAGE_WARNING",
            message="High dosage quantity query detected.",
            severity="WARNING"
        )
        ctx.state["safety_warning"] = "Warning: Requested dosage is unusually high. Please verify with a doctor."

    ctx.state["user_query"] = scrubbed_text
    audit_log(
        event_type="INPUT_PASS",
        message="Security checkpoint passed.",
        severity="INFO"
    )
    # The predecessor output to orchestrator is a types.Content with the scrubbed text
    return Event(
        output=types.Content(role="user", parts=[types.Part.from_text(text=scrubbed_text)]),
        route="PASS"
    )

@node
def security_event_handler(node_input: str) -> str:
    return f"Access Denied: {node_input}"

@node
def router(ctx: Context, node_input) -> Event:
    # node_input is the text output from orchestrator (natural language)
    resp = ""
    if hasattr(node_input, "parts") and node_input.parts:
        resp = "\n".join([p.text for p in node_input.parts if hasattr(p, "text") and p.text])
    elif isinstance(node_input, str):
        resp = node_input
    else:
        resp = str(node_input)

    ctx.state["orchestrator_response"] = resp

    # Check for the [SCHEDULE_APPOINTMENT: ...] marker
    match = re.search(r'\[SCHEDULE_APPOINTMENT:\s*(.+?)\]', resp)
    if match:
        appointment_details = match.group(1).strip()
        # Remove the marker from the user-facing response
        clean_resp = re.sub(r'\[SCHEDULE_APPOINTMENT:\s*.+?\]', '', resp).strip()
        ctx.state["appointment_to_schedule"] = appointment_details
        ctx.state["orchestrator_response"] = clean_resp
        audit_log(
            event_type="APPROVAL_REQUIRED",
            message=f"Appointment requires human confirmation: {appointment_details}",
            severity="INFO"
        )
        return Event(output=appointment_details, route="needs_approval")
    else:
        return Event(output=resp, route="no_approval")

@node
async def human_approval(ctx: Context, node_input: str):
    # HITL Node. If resume_inputs doesn't have our answer, request it.
    if not ctx.resume_inputs or "approve_visit" not in ctx.resume_inputs:
        yield RequestInput(
            interrupt_id="approve_visit",
            message=f"✋ Doctor visit scheduling request: '{node_input}'. Do you approve? (Reply 'yes' to approve, 'no' to decline)"
        )
        return
    
    # Process the response
    user_reply = ctx.resume_inputs["approve_visit"].strip().lower()
    if user_reply == "yes" or "yes" in user_reply:
        ctx.state["approval_status"] = "approved"
        yield Event(output="approved")
    else:
        ctx.state["approval_status"] = "rejected"
        yield Event(output="rejected")

@node
async def post_approval_handler(ctx: Context, node_input: str) -> str:
    appointment = ctx.state.get("appointment_to_schedule", "")
    if node_input == "approved":
        # In a real workflow we would invoke the doctor_coordinator or tool here to perform the schedule.
        # For simulation, we report the scheduling success.
        audit_log(
            event_type="APPOINTMENT_CONFIRMED",
            message=f"Appointment confirmed: {appointment}",
            severity="INFO"
        )
        return f"Appointment Confirmed: '{appointment}' has been successfully scheduled."
    else:
        audit_log(
            event_type="APPOINTMENT_DECLINED",
            message=f"Appointment booking declined by user: {appointment}",
            severity="INFO"
        )
        return f"Appointment Cancelled: Scheduling for '{appointment}' was declined."

@node
def final_output(ctx: Context, node_input: str):
    warning_text = ""
    if ctx.state.get("safety_warning"):
        warning_text = f"\n\n⚠️ {ctx.state.get('safety_warning')}"
    
    result_text = f"{node_input}{warning_text}"
    yield Event(
        content=types.Content(role="model", parts=[types.Part.from_text(text=result_text)])
    )
    yield Event(output=result_text)

# 5. Build and Wire the Workflow
# ADK 2.0 Edge Syntax:
#   Unconditional: (source, target)
#   Conditional:   (source, {route_key: target, ...})
workflow = Workflow(
    name="elder_care_workflow",
    edges=[
        ('START', security_checkpoint, {"PASS": orchestrator, "SECURITY_EVENT": security_event_handler}),
        (security_event_handler, final_output),
        (orchestrator, router, {"needs_approval": human_approval, "no_approval": final_output}),
        (human_approval, post_approval_handler),
        (post_approval_handler, final_output),
    ],
    state_schema=ElderCareState,
)

# 6. Initialize App
app = App(
    root_agent=workflow,
    name="app",
)

root_agent = workflow

