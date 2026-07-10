import config
from config import GMAIL_SCOPES, CALENDAR_SCOPES
from utils.logger import setup_logging

logger = setup_logging(
    name="manifest_builder",
    group="manifest_builder",
    use_date_folder=True
)

UTILITY_TOOLS = {"system", "llm", "text", "file", "invoke", "tavily"}
GOOGLE_OAUTH_TOOLS = {"gmail", "gcalendar", "calendar"}


def _normalize_tool_name(tool_name) -> str:
    return str(tool_name or "").strip().lower()


def _extract_required_tools(prebuilt_agent: dict) -> list[dict]:
    tools = prebuilt_agent.get("required_tools")
    if not isinstance(tools, list) or not tools:
        tools = prebuilt_agent.get("tools")

    normalized_tools = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue

        tool_name = _normalize_tool_name(tool.get("tool_name"))
        if not tool_name:
            continue

        normalized_tools.append({
            "tool_name": tool_name,
            "action_tools": tool.get("action_tools") or [],
        })

    return normalized_tools


def _build_default_authenticator(tool_names: list[str]) -> dict | None:
    if "gmail" in tool_names:
        logger.info("OAuth authenticator inferred: gmail")
        return {
            "required": True,
            "type": "google",
            "provider": "gmail",
            "scopes": GMAIL_SCOPES,
            "ui": {
                "buttonLabel": "Connect Gmail"
            },
            "output": {
                "tokenField": "google_access_token"
            }
        }

    if "gcalendar" in tool_names or "calendar" in tool_names:
        logger.info("OAuth authenticator inferred: gcalendar")
        return {
            "required": True,
            "type": "google",
            "provider": "gcalendar",
            "scopes": CALENDAR_SCOPES,
            "ui": {
                "buttonLabel": "Connect Google Calendar"
            },
            "output": {
                "tokenField": "google_access_token"
            }
        }

    logger.info("No OAuth authenticator required")
    return None


def _build_config_fields(prebuilt_agent: dict) -> tuple[list[dict], dict]:
    input_variables = prebuilt_agent.get("input_variables")
    config_fields = []
    default_values = {}

    if isinstance(input_variables, list):
        for variable in input_variables:
            if not isinstance(variable, dict):
                continue

            name = str(variable.get("name") or "").strip()
            if not name:
                continue

            raw_type = str(variable.get("type") or "string").strip().lower()
            field_type = "textarea" if raw_type in {"text", "textarea"} else "text"
            label = variable.get("label") or name.replace("_", " ").title()

            config_fields.append({
                "name": name,
                "label": label,
                "type": field_type,
                "required": bool(variable.get("required", False)),
                "placeholder": variable.get("description") or "",
            })
            default_values[name] = ""

    if config_fields:
        logger.info("Using %d config field(s) from input_variables", len(config_fields))
        return config_fields, default_values

    return (
        [
            {
                "name": "user_query",
                "label": "What would you like the agent to do?",
                "type": "textarea",
                "required": True,
                "placeholder": "e.g. Send a follow-up email to john@example.com",
            }
        ],
        {"user_query": ""},
    )


def build_agent_manifest(prebuilt_agent: dict) -> dict:
    """
    Build the manifest we send to the partner.
    """
    logger.info("build_agent_manifest started")

    agent_id = prebuilt_agent["prebuilt_agent_id"]
    tools = _extract_required_tools(prebuilt_agent)
    tool_names = [t["tool_name"] for t in tools]

    logger.info("Building manifest for agent_id=%s tool_names=%s", agent_id, tool_names)
    logger.debug(
        "Prebuilt agent snapshot: id=%s name=%s active=%s tools=%d",
        agent_id,
        prebuilt_agent.get("agent_name", "Untitled Agent"),
        prebuilt_agent.get("is_active", True),
        len(tool_names),
    )

    explicit_authenticator = prebuilt_agent.get("authenticator")
    if isinstance(explicit_authenticator, dict) and explicit_authenticator:
        logger.info("Using authenticator from prebuilt payload")
        authenticator = explicit_authenticator
    else:
        authenticator = _build_default_authenticator(tool_names)

    config_fields, default_values = _build_config_fields(prebuilt_agent)
    config_field_names = {field.get("name") for field in config_fields}

    for tool_name in tool_names:
        if tool_name in GOOGLE_OAUTH_TOOLS or tool_name in UTILITY_TOOLS:
            continue

        field_name = f"{tool_name}_api_key"
        if field_name in config_field_names:
            continue

        logger.info("Adding config field for tool=%s field=%s", tool_name, field_name)
        config_fields.append({
            "name": field_name,
            "label": f"{tool_name.title()} API Key / Token",
            "type": "password",
            "required": True,
            "placeholder": f"Your {tool_name.title()} authorization token",
        })
        default_values[field_name] = ""

    execute_url = f"{config.MONOREPO_PUBLIC_URL}/api/v1/agent/execute"
    logger.info("Manifest execution endpoint resolved to %s", execute_url)

    query_field = "user_query" if "user_query" in config_field_names else None
    if not query_field:
        query_field = "input_text" if "input_text" in config_field_names else None
    if not query_field and config_fields:
        query_field = config_fields[0]["name"]
    if not query_field:
        query_field = "user_query"

    body_template = {
        "prebuilt_agent_id": agent_id,
        "user_query": f"{{{{config.{query_field}}}}}",
        "credentials": {}
    }

    for tool_name in tool_names:
        if tool_name in UTILITY_TOOLS:
            continue
        if tool_name in GOOGLE_OAUTH_TOOLS:
            body_template["credentials"][tool_name] = "{{auth.google_access_token}}"
            logger.debug("Credential mapping added for %s via auth token", tool_name)
        else:
            body_template["credentials"][tool_name] = f"{{{{config.{tool_name}_api_key}}}}"
            logger.debug("Credential mapping added for %s via config.%s_api_key", tool_name, tool_name)

    manifest = {
        "id": f"agent_{agent_id}",
        "title": prebuilt_agent.get("agent_name", "Untitled Agent"),
        "name": prebuilt_agent.get("agent_name", "Untitled Agent"),
        "description": prebuilt_agent.get("agent_description", ""),
        "status": "active" if prebuilt_agent.get("is_active", True) else "inactive",
        "configFields": config_fields,
        "defaultValues": default_values,
        "execution": {
            "endpoint": execute_url,
            "method": "POST",
            "headers": {
                "Content-Type": "application/json",
                "X-Partner-Key": "{{partnerApiKey}}"
            },
            "auth": {
                "type": "api_key",
                "headerName": "X-Partner-Key",
                "credentialRef": "partnerApiKey"
            },
            "queryParams": [],
            "bodyTemplate": body_template,
            "timeoutMs": 30000
        }
    }

    if authenticator:
        manifest["authenticator"] = authenticator

    logger.info(
        "Manifest built successfully for agent_id=%s title=%s status=%s",
        agent_id,
        manifest["title"],
        manifest["status"],
    )
    logger.debug("Manifest config field names: %s", [field["name"] for field in config_fields])
    logger.debug("Manifest default values keys: %s", list(default_values.keys()))
    logger.debug("Manifest authenticator present: %s", bool(authenticator))
    logger.debug("Manifest execution body template: %s", body_template)
    logger.debug("Manifest final payload: %s", manifest)

    return manifest

